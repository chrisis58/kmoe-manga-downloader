"""下载准备的共同边界：保持卷身份、复用受限引擎、禁止运行本机命令。"""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp import ClientSession

from kmdr import engine as api
from kmdr.engine._downloads import single
from kmdr.engine._downloads.planning import PlannedDownloader
from kmdr.kmoe.client import DownloadSource, KmoeClient
from kmdr.kmoe.models import VolumeType
from tests.mcp.support import call, connect, running
from tests.offline_support import mock_response


@pytest.mark.parametrize("origin", ["https://dlkm.kmoe8.com", "https://dlkm.kmoe8.com:8443", "https://dlkm.kmoe8.com.invalid"])
def test_builtin_cdn_is_an_exact_file_only_grant(service_args, download_site, monkeypatch, origin):
    sent = []

    async def source(self, book, volume, *, cookies, on_response, **kwargs):
        on_response()
        return DownloadSource(f"{origin}/fixture", {"Authorization": "fixture-private"}, cookies)

    @asynccontextmanager
    async def transfer(session, url, **options):
        sent.append((str(url.origin()), options["cookies"], options["headers"]))
        yield mock_response(b"offline")

    monkeypatch.setattr(KmoeClient, "refer_source", source)
    monkeypatch.setattr(ClientSession, "get", transfer)

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            await call(client, "get_book_details", {"book_url": f"{origin}/c/A.htm"}, error=41)
            args = {"book_url": download_site.book.url, "volume_ids": ["01"], "method": "refer", "multipart": "disable"}
            batch = (await call(client, "submit_download", args))["data"]
            while True:
                data = (await call(client, "get_progress", {"batch_id": batch["batch_id"]}))["data"]
                if data["result"] is not None:
                    return data["state"]
                await asyncio.sleep(0.02)

    state = asyncio.run(asyncio.wait_for(exercise(), 15))
    if origin == "https://dlkm.kmoe8.com":
        assert state == "succeeded" and download_site.target("01").read_bytes() == b"offline"
        assert sent == [(origin, None, {"Accept-Encoding": "identity"})]
    else:
        assert state == "failed" and not sent and not download_site.target("01").exists()


@pytest.mark.parametrize(
    ("method", "pool", "kind", "multipart"),
    [
        ("refer", False, api.ReferViaDownloader, "auto"),
        ("refer", True, api.FailoverReferViaDownloader, "try"),
        ("direct", False, api.DirectDownloader, "disable"),
        ("direct", True, api.FailoverDirectDownloader, "auto"),
    ],
)
def test_option_mapping_is_per_request(service_args, download_site, monkeypatch, method, pool, kind, multipart):
    observed = []
    plan = PlannedDownloader.plan

    async def record(self, account, details, selection, options):
        observed.append((type(self), selection, options))
        return await plan(self, account, details, selection, options)

    monkeypatch.setattr(PlannedDownloader, "plan", record)
    book = {"book_url": download_site.book.url}

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            request = dict(book, volume_ids=["03", "01"], method=method, format="mobi", use_pool=pool, vip=True, multipart=multipart)
            data = (await call(client, "plan_download", request))["data"]
            assert [v["id"] for v in data["selected"]] == ["01", "03"]
            assert (data["method"], data["use_pool"], data["format"]) == (method, pool, "mobi")
            options = api.DownloadOptions(
                format="mobi", callback="", vip=True, try_multi_part=multipart == "try", disable_multi_part=multipart == "disable"
            )
            assert observed.pop() == (kind, api.VolumeSelection(ids={"03", "01"}), options)
            second = await call(client, "plan_download", dict(book, filters={"type": "all"}))
            assert second["data"]["format"] == "epub" and len(second["data"]["selected"]) == 3
            assert observed.pop() == (api.ReferViaDownloader, api.VolumeSelection(), api.DownloadOptions(callback=""))

    asyncio.run(asyncio.wait_for(exercise(), 15))


def test_ids_and_filters_preserve_volume_identity(service_args, download_site):
    site = download_site
    first, second, third = site.volumes
    site.volumes = (first, replace(second, name=first.name, vol_type=VolumeType.EXTRA, id="Ab"), replace(third, vol_type=VolumeType.EXTRA))
    book = {"book_url": site.book.url}

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            result = await call(client, "search_volumes", dict(book, keyword=first.name))
            ids = [item["id"] for item in result["data"]["volumes"]]
            assert ids == ["01", "Ab"]
            for key in ids:
                payload = await call(client, "plan_download", dict(book, volume_ids=[key]))
                assert [v["id"] for v in payload["data"]["selected"]] == [key]
            for case, expected in [
                ({"volume_ids": []}, []),
                ({"filters": {"indices": []}}, []),
                ({"filters": {"indices": [1, 2, 3], "type": "extra", "max_size_mb": 3, "limit": 1}}, ["Ab"]),
                ({"filters": {"indices": [3, 2], "limit": 1}}, ["Ab"]),
                ({"filters": {"max_size_mb": 0}}, []),
            ]:
                data = (await call(client, "plan_download", {**book, **case}))["data"]
                assert [item["id"] for item in data["selected"]] == expected
            for key in ("1", "ab", "unknown"):
                await call(client, "plan_download", dict(book, volume_ids=[key]), error=41)
            site.pages.clear()
            for tool in ("plan_download", "submit_download"):
                for option in ("callback", "dest", "retry", "proxy", "num_workers", "per_cred_ratio", "username", "plan", "strategy"):
                    await call(client, tool, {**book, "volume_ids": ["01"], option: "private"}, error=41)
                for case in (
                    {},
                    {"filters": {}},
                    {"filters": {"limit": 0}},
                    {"filters": {"indices": [True]}},
                    {"volume_ids": [], "filters": {"type": "all"}},
                ):
                    await call(client, tool, {**book, **case}, error=41)
            assert not site.pages

    asyncio.run(asyncio.wait_for(exercise(), 15))


def test_mcp_disables_callback_without_changing_cli(service_args, download_site, monkeypatch, tmp_path):
    site = download_site
    template = "offline-marker {v.id}"
    data = json.loads(site.config.read_bytes())
    data["option"]["callback"] = template
    site.config.write_text(json.dumps(data), encoding="ascii")
    shell = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(single, "subprocess", SimpleNamespace(run=shell))
    monkeypatch.setattr(ClientSession, "get", lambda *args, **kwargs: response())
    site.target("02").parent.mkdir()
    site.target("02").write_bytes(b"exists")

    started, resume = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def response():
        started.set()
        await resume.wait()
        yield mock_response(b"offline")

    completed = asyncio.Event()
    execute = single.SingleDownloader._download_volume

    async def observe(self, task, context):
        result = await execute(self, task, context)
        if result.state == api.VolumeState.COMPLETED:
            completed.set()
        return result

    async def exercise():
        args = {"book_url": site.book.url, "volume_ids": ["01", "02"], "method": "direct", "multipart": "disable"}
        async with running(*service_args) as url, connect(url) as client:
            for tool in ("plan_download", "submit_download"):
                payload = await call(client, tool, args)
                assert [w["code"] for w in payload["warnings"]].count("CALLBACK_DISABLED") == 1
                assert "offline-marker" not in str(payload) and "fixture-private" not in str(payload)
                assert payload["data"]["summary"]["skipped"] == 1
            try:
                await asyncio.wait_for(started.wait(), 5)
                site.book = replace(site.book, author="甲、乙", region="地区", language="中文", description="新简介")
                second = (await call(client, "submit_download", dict(args, volume_ids=["01"])))["data"]
                assert not second["tasks"] and second["skipped"][0]["skip_reason"] == "duplicate"
                assert second["skipped"][0]["original_batch_id"] == payload["data"]["batch_id"]
                assert payload["data"]["tasks"][0]["filename"] == site.target("01").name
            finally:
                resume.set()
            await asyncio.wait_for(completed.wait(), 5)
            assert site.target("01").read_bytes() == b"offline" and site.target("02").read_bytes() == b"exists"
            shell.assert_not_called()

    with monkeypatch.context() as patch:
        patch.setattr(single.SingleDownloader, "_download_volume", observe)
        asyncio.run(asyncio.wait_for(exercise(), 15))
    assert json.loads(site.config.read_bytes())["option"]["callback"] == template
    from kmdr.frontend.terminal.cli import execute as cli

    assert cli(["--mode", "log", "download", "-d", str(tmp_path), "-l", site.book.url, "-v", "3", "-m", "2", "--disable-multi-part"]) == 0
    shell.assert_called_once_with("offline-marker 03", shell=True, check=True)
