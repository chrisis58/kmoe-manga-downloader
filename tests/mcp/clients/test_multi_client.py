"""两个独立的回环 SDK 客户端共享真实调度器和文件传输，只在站点发送边界使用内存响应。"""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from aiohttp import ClientSession
from jsonschema import Draft202012Validator
from mcp import MCPError

from kmdr.engine._accounts.pool import CredentialPool
from kmdr.kmoe._pages import SearchPage
from kmdr.kmoe.client import DownloadSource, KmoeClient
from kmdr.kmoe.errors import SiteRejected
from tests.mcp.support import call, connect, running
from tests.offline_support import mock_response

_DOWNLOAD = {"book_url", "volume_ids", "filters", "format", "method", "use_pool", "vip", "multipart"}
_INPUTS = {
    "search_books": {"keyword", "page"},
    "get_book_details": {"book_url"},
    "search_volumes": {"book_url", "keyword", "type", "indices", "page", "page_size"},
    "get_quota": set(),
    "plan_download": _DOWNLOAD,
    "submit_download": _DOWNLOAD,
    "get_progress": {"batch_id", "task_id"},
    "cancel_batch": {"batch_id"},
}
_CDN = "https://cdn.kmdr.invalid"


@pytest.fixture
def shared(download_site, service_args, monkeypatch, caplog, capsys):
    config = json.loads(download_site.config.read_bytes())
    config["option"]["num_workers"] = 2
    download_site.config.write_text(json.dumps(config), encoding="ascii")
    service_args[0].allow_file_origin = [_CDN]

    async def search(self, keyword, page, *, cookies):
        assert cookies == {"sid": "alpha"}
        return SearchPage((replace(download_site.book, name=keyword),), page, 1)

    monkeypatch.setattr(KmoeClient, "search", search)
    yield download_site
    # 启动目录只允许展示给本机；下载来源、账号和令牌在日志和本机输出也不得出现。
    messages = caplog.text + str(capsys.readouterr())
    assert all(marker not in messages for marker in ("fixture-private", "alpha", "beta", "A" * 43, "denied.invalid", _CDN))


async def _discover(client, site):
    definitions = (await client.list_tools()).tools
    tools = {tool.name: tool for tool in definitions}
    assert len(definitions) == len(_INPUTS) and tools.keys() == _INPUTS.keys()
    for name, tool in tools.items():
        assert tool.description and tool.input_schema["additionalProperties"] is False
        assert set(tool.input_schema["properties"]) == _INPUTS[name]
        assert set(tool.output_schema["properties"]) == {"data", "warnings", "error"}

    async def invoke(name, arguments, *, error=None):
        tool = tools[name]
        assert Draft202012Validator(tool.input_schema).is_valid(arguments) == (error != 41)
        payload = await call(client, name, arguments, error=error)
        Draft202012Validator(tool.output_schema).validate(payload)
        for marker in ("fixture-private", "alpha", "beta", "A" * 43, "denied.invalid", _CDN, site.target("01").parent.parent.name):
            assert marker not in str(payload)
        return payload

    return invoke


async def _terminal(invoke, batch):
    while True:
        result = await invoke("get_progress", {"batch_id": batch["batch_id"]})
        if result["data"]["result"] is not None:
            return result
        await asyncio.sleep(0.02)


async def _prepare(client, site, index, pooled):
    invoke = await _discover(client, site)
    with pytest.raises(MCPError) as denied:
        await client.call_tool("login", {"password": "fixture-private"})
    assert denied.value.code == -32602 and "fixture-private" not in str(denied.value)
    await invoke("get_quota", {"account": "fixture-private"}, error=41)
    keyword = f"虚构搜索{index}"
    page = (await invoke("search_books", {"keyword": keyword}))["data"]
    assert page["count"] == 1 and page["books"][0]["name"] == keyword
    book = {"book_url": page["books"][0]["url"]}
    details = (await invoke("get_book_details", book))["data"]
    assert details["book"]["name"] == site.book.name and details["volume_summary"]["total"] == 3
    found = (await invoke("search_volumes", {**book, "indices": [index]}))["data"]
    assert found["total"] == 1 and found["volumes"][0]["id"] == f"{index:02}"
    assert (await invoke("get_quota", {}))["data"]["available_mb"] == 200
    args = {**book, "volume_ids": [found["volumes"][0]["id"]], "method": "direct", "multipart": "disable", "use_pool": pooled}
    await invoke("submit_download", {**args, "callback": "fixture-private"}, error=41)
    preview = (await invoke("plan_download", args))["data"]
    assert preview["pending"] == found["volumes"] and preview["use_pool"] is pooled
    assert preview["check"]["available_mb"] == (400 if pooled else 200)
    return invoke, args


def test_both_clients_use_all_tools_and_share_capacity_and_reservations(service_args, shared, monkeypatch):
    reservations = []
    reserve = CredentialPool.reserve

    def observe(pool, ref, size_mb):
        tx = reserve(pool, ref, size_mb)
        if tx is not None:
            reservations.append((pool, ref))
        return tx

    monkeypatch.setattr(CredentialPool, "reserve", observe)

    async def exercise():
        started = {key: asyncio.Event() for key in ("01", "02", "03")}
        release = asyncio.Event()
        active, sent = set(), []

        @asynccontextmanager
        async def transfer(session, url, **options):
            key = url.path.split("/")[3]
            assert options["cookies"] == {"sid": "alpha"} and options["headers"] == {"Accept-Encoding": "identity"}
            active.add(key)
            sent.append((key, len(active)))
            started[key].set()
            try:
                await release.wait()
                yield mock_response(key.encode())
            finally:
                active.remove(key)

        monkeypatch.setattr(ClientSession, "get", transfer)
        async with running(*service_args) as url, connect(url) as left, connect(url) as right:
            (one, single), (two, pooled) = await asyncio.gather(_prepare(left, shared, 1, False), _prepare(right, shared, 2, True))
            assert not sent and not reservations
            try:
                first, second = await asyncio.gather(one("submit_download", single), two("submit_download", pooled))
                a, b = first["data"], second["data"]
                await asyncio.gather(started["01"].wait(), started["02"].wait())
                assert active == {"01", "02"} and a["batch_id"] != b["batch_id"]
                ((pool, ref),) = reservations
                assert pool.reserved(ref) == 3

                # 两个名额已分别被不同客户端占用；重提不转移所有权，不重复预留。
                c = (await two("submit_download", {**single, "volume_ids": ["01", "02", "03"]}))["data"]
                assert len(c["skipped"]) == 2
                for skipped, owner in zip(c["skipped"], (a, b)):
                    assert skipped["skip_reason"] == "duplicate" and skipped["original_batch_id"] == owner["batch_id"]
                    assert skipped["original_task_id"] == owner["tasks"][0]["task_id"]
                queued = (await one("get_progress", {"batch_id": c["batch_id"]}))["data"]
                assert queued["tasks"][0]["state"] == "queued" and not started["03"].is_set()
                assert (await two("cancel_batch", {"batch_id": a["batch_id"]}))["data"]["state"] == "stopping"
                await started["03"].wait()
                assert active == {"02", "03"} and pool.reserved(ref) == 3
                assert (await two("get_progress", {"task_id": b["tasks"][0]["task_id"]}))["data"]["state"] == "running"
                assert (await one("cancel_batch", {"batch_id": b["batch_id"]}))["data"]["state"] == "stopping"
                cancelled = await asyncio.gather(_terminal(one, a), _terminal(two, b))
                assert [item["data"]["state"] for item in cancelled] == ["cancelled", "cancelled"]
                assert not pool.reserved(ref) and active == {"03"}
            finally:
                release.set()
            final = (await _terminal(one, c))["data"]
            assert final["state"] == "succeeded" and final["summary"]["completed"] == 1 and final["summary"]["skipped"] == 2
            assert [count for _, count in sent] == [1, 2, 2] and len(reservations) == 1
            assert not shared.target("01").exists() and not shared.target("02").exists() and shared.target("03").read_bytes() == b"03"

    asyncio.run(asyncio.wait_for(exercise(), 25))
    assert all(not item["user_quota"].get("unsynced_usage") for item in json.loads(shared.config.read_bytes())["cred_pool"])


@pytest.mark.parametrize("blocked", ["01", "02"])
def test_failover_and_denied_redirect_are_isolated_across_clients(service_args, shared, monkeypatch, blocked):
    attempts = []

    async def source(self, book, volume, *, cookies, on_response, **kwargs):
        attempts.append((volume, cookies["sid"]))
        on_response()
        if cookies["sid"] == "alpha":
            raise SiteRejected("QUOTA_EXCEEDED", "fixture-private")
        return DownloadSource(f"{_CDN}/{volume}?token=fixture-private", {"Authorization": "fixture-private"}, cookies)

    monkeypatch.setattr(KmoeClient, "refer_source", source)

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        sent = []

        @asynccontextmanager
        async def transfer(session, url, **options):
            origin = str(url.origin())
            sent.append((origin, url.path))
            assert not options["allow_redirects"] and options["headers"] == {"Accept-Encoding": "identity"}
            if origin == "https://kxx.moe":
                assert options["cookies"] == {"sid": "alpha"}
                redirect = f"{_CDN}/01?token=fixture-private"
            else:
                assert origin == _CDN and options["cookies"] is None
                if url.path == "/01":
                    entered.set()
                    await release.wait()
                if url.path != f"/{blocked}":
                    yield mock_response(b"saved")
                    return
                redirect = "https://denied.invalid/fixture-private"
            response = mock_response(headers={"Location": redirect})
            response.status = 302
            yield response

        monkeypatch.setattr(ClientSession, "get", transfer)
        async with running(*service_args) as url, connect(url) as left, connect(url) as right:
            one, two = await asyncio.gather(_discover(left, shared), _discover(right, shared))
            common = {"book_url": shared.book.url, "multipart": "disable"}
            try:
                single = (await one("submit_download", {**common, "volume_ids": ["01"], "method": "direct"}))["data"]
                await entered.wait()
                pooled = (await two("submit_download", {**common, "volume_ids": ["02"], "use_pool": True}))["data"]
                pool_result = await _terminal(one, pooled)
                assert [item["code"] for item in pool_result["warnings"]] == ["QUOTA_REJECTED"]
                assert (await two("get_progress", {"batch_id": single["batch_id"]}))["data"]["state"] == "running"
            finally:
                release.set()
            single_result = await _terminal(two, single)
            assert not single_result["warnings"]
            for key, payload in (("01", single_result), ("02", pool_result)):
                batch = payload["data"]
                (item,) = batch["result"]["volumes"]
                assert item["volume"]["id"] == key
                if key == blocked:
                    failure = batch["result"]["first_failure"]
                    assert batch["state"] == "failed" and failure["code"] == 51 and failure["diagnostic"] == "FILE_ORIGIN_DENIED"
                    assert "核实" in failure["hint"] and "--allow-file-origin" in failure["hint"]
                    task = (await two("get_progress", {"task_id": item["task_id"]}))["data"]
                    assert failure == item["error"] == task["result"]["error"]
                    assert not shared.target(key).exists()
                else:
                    assert batch["state"] == "succeeded" and shared.target(key).read_bytes() == b"saved"
            assert attempts == [("02", "alpha"), ("02", "beta")]
            assert sent == [("https://kxx.moe", "/dl/A/01/1/2/0/"), (_CDN, "/01"), (_CDN, "/02")]

    asyncio.run(asyncio.wait_for(exercise(), 20))
    saved = json.loads(shared.config.read_bytes())
    assert saved["username"] == "alpha" and [item["user_quota"]["unsynced_usage"] for item in saved["cred_pool"]] == [3, 3]
