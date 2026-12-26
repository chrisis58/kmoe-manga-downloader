"""停服同时遇到传输、不可中断的发布和保存、尚未回答的工具。"""

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import ClientSession

from kmdr import engine as api
from kmdr.engine._config import store
from kmdr.engine._transfer.root import RestrictedRoot
from kmdr.frontend.mcp.http import server
from kmdr.frontend.mcp.tools.batches import progress
from tests.mcp.support import call, connect, post_call
from tests.offline_support import mock_response


def test_shutdown_joins_all_work(service_args, download_site, monkeypatch):
    args, listener = service_args
    site = download_site
    config = json.loads(site.config.read_bytes())
    config["option"]["num_workers"] = 2
    site.config.write_text(json.dumps(config), encoding="ascii")
    uploading, stopped = asyncio.Event(), asyncio.Event()
    queried, interrupted = asyncio.Event(), asyncio.Event()
    publishing, published, release_file = threading.Event(), threading.Event(), threading.Event()
    saving, saved, release_save = threading.Event(), threading.Event(), threading.Event()
    rename, write = RestrictedRoot.rename, store._write
    destinations = []
    requests = []

    def publish(root, source, target):
        destinations.append(Path(target))
        publishing.set()
        assert release_file.wait(10)
        rename(root, source, target)
        published.set()

    def save(*args, **kwargs):
        saving.set()
        assert release_save.wait(10)
        write(*args, **kwargs)
        saved.set()

    async def chunks(size):
        yield b"part"
        uploading.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    @asynccontextmanager
    async def respond(self, url, **kwargs):
        requests.append(url)
        response = mock_response(b"complete")
        if len(requests) == 2:
            response.content.iter_chunked = chunks
        yield response

    async def blocked(ctx, args):
        queried.set()
        try:
            await asyncio.Event().wait()
        finally:
            interrupted.set()

    async def busy(task):
        with pytest.raises(api.ConfigInUseError):
            async with api.KmdrEngine():
                pytest.fail("配置在服务收尾前已释放")
        assert not task.done()

    async def exercise():
        app = server.ServiceApp(args)
        http = server.make_server(app)
        task = asyncio.create_task(http.serve(sockets=[listener]))
        pending = []
        try:
            while not http.started:
                assert not task.done()
                await asyncio.sleep(0.01)
            url = f"http://127.0.0.1:{args.port}/mcp"
            selection = {"book_url": site.book.url, "volume_ids": ["01", "02", "03"], "method": "direct", "multipart": "disable"}
            async with connect(url) as client:
                receipt = (await call(client, "submit_download", selection))["data"]
                assert len(receipt["tasks"]) == 3
            await asyncio.wait_for(uploading.wait(), 4)
            assert await asyncio.to_thread(publishing.wait, 4)
            # 第三个卷仍排队。发起实际查询，等账号变更保存到替换配置前再停止服务。
            monkeypatch.setattr(store, "_write", save)
            site.balances["alpha"] = 123
            pending.append(asyncio.create_task(post_call(url, "get_progress", {"batch_id": receipt["batch_id"]})))
            pending.append(asyncio.create_task(post_call(url, "get_quota", {})))
            await asyncio.wait_for(queried.wait(), 4)
            assert await asyncio.to_thread(saving.wait, 4)
            task.cancel()
            await asyncio.wait_for(interrupted.wait(), 4)
            assert app._ready is None and not saved.is_set() and not published.is_set()
            await busy(task)
            release_save.set()
            assert await asyncio.to_thread(saved.wait, 4)
            await asyncio.wait_for(stopped.wait(), 4)
            task.cancel()
            await busy(task)
            assert not published.is_set() and not destinations[0].exists()
            release_file.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert published.is_set() and not app.failure
            assert [reply.status_code for reply in await asyncio.gather(*pending)] == [503, 503]
        finally:
            release_save.set()
            release_file.set()
            http.should_exit = True
            await asyncio.gather(task, *pending, return_exceptions=True)

        assert len(requests) == 2 and len(destinations) == 1 and destinations[0].read_bytes() == b"complete"
        partial = ({site.target("01"), site.target("02")} - set(destinations)).pop()
        assert Path(str(partial) + ".downloading").read_bytes() == b"part" and not partial.exists()
        assert not site.target("03").exists()
        async with api.KmdrEngine():
            data = json.loads(site.config.read_bytes())
            assert data["mcp"] == config["mcp"]
            assert data["cred_pool"][0]["user_quota"]["total"] == 123

    monkeypatch.setattr(ClientSession, "get", respond)
    monkeypatch.setattr(RestrictedRoot, "rename", publish)
    monkeypatch.setattr(progress, "get_progress", blocked)
    asyncio.run(asyncio.wait_for(exercise(), 20))
