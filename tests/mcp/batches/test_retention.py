"""批次属于一次服务期，不属于连接或登录；历史不落盘。"""

import asyncio
import json
import socket

import pytest

from kmdr import engine as api
from kmdr.frontend.mcp.http import server
from tests.mcp.support import call, connect, running


async def _unavailable(client, batch, task):
    for tool, key, value in (("get_progress", "task_id", task), ("get_progress", "batch_id", batch), ("cancel_batch", "batch_id", batch)):
        result = await call(client, tool, {key: value}, error=49)
        assert value not in str(result)


def test_retained_history_and_eviction_without_site_auth(service_args, download_site, monkeypatch):
    site = download_site
    site.target("03").parent.mkdir()
    site.target("03").write_bytes(b"existing")
    selected = {"book_url": site.book.url, "volume_ids": ["01"]}
    args, _ = service_args
    finished = asyncio.Event()

    async def complete(self, task, context):
        finished.set()
        return api.VolumeResult(task.volume, api.VolumeState.COMPLETED, task.task_id)

    def forbid(*args, **kwargs):
        pytest.fail("历史查询与取消不需要站点或等待工具")

    monkeypatch.setattr(server, "KmdrEngine", lambda **kwargs: api.KmdrEngine(history_limit=1, **kwargs))
    monkeypatch.setattr(api.ReferViaDownloader, "_download_volume", complete)
    monkeypatch.setattr(api.ReferViaDownloader, "watch", forbid)
    monkeypatch.setattr(api.ReferViaDownloader, "wait", forbid)

    async def exercise():
        async with running(*service_args) as url:
            async with connect(url) as client:
                await _unavailable(client, "missing-batch", "missing-task")
                receipt = (await call(client, "submit_download", selected))["data"]
                batch, task = receipt["batch_id"], receipt["tasks"][0]["task_id"]
                await finished.wait()
            async with connect(url) as client:
                with monkeypatch.context() as patch:
                    patch.setattr(api.DefaultAuthenticator, "authenticate", forbid)
                    patch.setattr(api.DefaultAccountManager, "status", forbid)
                    patch.setattr(api.DefaultLister, "list", forbid)
                    while True:
                        state = (await call(client, "get_progress", {"batch_id": batch}))["data"]
                        if state["result"] is not None:
                            break
                        await asyncio.sleep(0.01)
                    assert state["state"] == "succeeded"
                    assert (await call(client, "get_progress", {"task_id": task}))["data"] == state["tasks"][0]
                    assert (await call(client, "cancel_batch", {"batch_id": batch}))["data"] == state
                latest = (await call(client, "submit_download", dict(selected, volume_ids=["03"])))["data"]
                await _unavailable(client, batch, task)
                retained = latest["batch_id"]
                assert (await call(client, "get_progress", {"batch_id": retained}))["data"]["state"] == "succeeded"
        raw = site.config.read_bytes()
        assert all(key.encode() not in raw for key in (batch, task, retained))
        assert json.loads(raw)["mcp"] == {"access_token": "A" * 43}
        # 新运行使用相同配置，仍能用原令牌，但不能凭上次运行的标识读取或取消工作。
        with socket.socket() as listener:
            listener.bind((args.host, 0))
            args.port = listener.getsockname()[1]
            monkeypatch.setattr(api.DefaultAuthenticator, "authenticate", forbid)
            async with running(args, listener) as url, connect(url) as client:
                await _unavailable(client, retained, task)
        assert site.config.read_bytes() == raw and site.target("03").read_bytes() == b"existing"

    asyncio.run(asyncio.wait_for(exercise(), 15))
