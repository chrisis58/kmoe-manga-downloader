"""受限规划线程不可被 TCP 断连或服务任务取消遗留在引擎作用域之外。"""

import asyncio
import threading
from unittest.mock import AsyncMock

import pytest

from kmdr.engine import ConfigInUseError, KmdrEngine
from kmdr.engine._downloads import planning
from kmdr.engine._runtime.context import EngineContext
from kmdr.frontend.mcp.http import server
from tests.mcp.support import call_packet


@pytest.mark.parametrize("version", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("disconnect", [False, True], ids=["stop-preview", "disconnect-submit"])
def test_shutdown_joins_restricted_target_scan(service_args, download_site, monkeypatch, version, disconnect):
    args, listener = service_args
    scan = planning._targets
    close = EngineContext._close_resources
    plan = planning.PlannedDownloader.plan
    submit = AsyncMock(side_effect=AssertionError("已取消的规划不能进入接收"))
    release, finished = threading.Event(), threading.Event()

    async def exercise():
        loop = asyncio.get_running_loop()
        scanning, cancelled, closing = asyncio.Event(), asyncio.Event(), asyncio.Event()
        closed_after_scan = []

        def hold(name, selected, options, root):
            assert root is not None
            loop.call_soon_threadsafe(scanning.set)
            assert release.wait(10)
            try:
                return scan(name, selected, options, root)
            finally:
                finished.set()

        async def observe_plan(self, *args, **kwargs):
            try:
                return await plan(self, *args, **kwargs)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        async def observe_close(context):
            closing.set()
            await close(context)
            closed_after_scan.append(finished.is_set())

        monkeypatch.setattr(planning, "_targets", hold)
        monkeypatch.setattr(planning.PlannedDownloader, "plan", observe_plan)
        monkeypatch.setattr(planning.PlannedDownloader, "submit", submit)
        monkeypatch.setattr(EngineContext, "_close_resources", observe_close)
        app = server.ServiceApp(args)
        http = server.make_server(app)
        service = asyncio.create_task(http.serve(sockets=[listener]))
        writer = None
        try:
            while not http.started:
                assert not service.done()
                await asyncio.sleep(0.01)
            reader, writer = await asyncio.open_connection(args.host, args.port)
            name = "submit_download" if disconnect else "plan_download"
            writer.write(call_packet(args, version, name, {"book_url": download_site.book.url, "volume_ids": ["01"]}))
            await writer.drain()
            await asyncio.wait_for(scanning.wait(), 5)
            if disconnect:
                writer.close()
                await writer.wait_closed()
                await asyncio.wait_for(cancelled.wait(), 5)
            service.cancel()
            await asyncio.wait_for(cancelled.wait(), 5)
            await asyncio.wait_for(closing.wait(), 5)
            service.cancel()
            # 先确认已进入关闭流程，再核对重复取消不会提前释放独占。
            with pytest.raises(ConfigInUseError):
                async with KmdrEngine():
                    pytest.fail("规划检查尚在进行时已可重新取得独占")
            assert not service.done() and not finished.is_set()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await service
            assert closed_after_scan == [True] and app.failure is None
            if not disconnect:
                assert (await reader.readline()).startswith(b"HTTP/1.1 503")
        finally:
            release.set()
            if writer is not None:
                writer.close()
                await writer.wait_closed()
            http.should_exit = True
            await asyncio.gather(service, return_exceptions=True)
        submit.assert_not_awaited()
        async with KmdrEngine():
            assert not download_site.target("01").exists()

    asyncio.run(asyncio.wait_for(exercise(), 20))
