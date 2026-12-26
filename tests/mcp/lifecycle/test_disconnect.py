"""在真实回环 HTTP 请求的三个边界关闭 TCP；不直接取消应用处理任务。"""

import asyncio
import threading

import pytest

from kmdr.engine import ReferViaDownloader, VolumeResult, VolumeState
from kmdr.engine._scheduling import tasks
from kmdr.frontend.mcp.tools.batches import progress
from kmdr.frontend.mcp.tools.downloads import submission
from tests.mcp.support import call, call_packet, connect, running

pytestmark = pytest.mark.parametrize("version", ["2025-11-25", "2026-07-28"])
SELECTION = {"book_url": "/c/A.htm", "volume_ids": ["01", "02"]}


async def _disconnect(args, version, name, arguments, reached):
    """发出一条完整请求；由服务端信号确定断开时刻，不等回执或依赖固定延迟。"""
    packet = call_packet(args, version, name, arguments)
    _, writer = await asyncio.open_connection(args.host, args.port)
    try:
        writer.write(packet)
        await writer.drain()
        await asyncio.wait_for(reached.wait(), 5)
    finally:
        writer.close()
        await writer.wait_closed()


async def _terminal(client, batch_id):
    while True:
        batch = (await call(client, "get_progress", {"batch_id": batch_id}))["data"]
        if batch["result"] is not None:
            return batch
        await asyncio.sleep(0.05)


def test_disconnect_during_admission_scan_leaves_no_batch(service_args, download_site, monkeypatch, version):
    async def exercise():
        loop = asyncio.get_running_loop()
        scanning, cancelled = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        submitting = loop.create_future()
        inspect = tasks._inspect
        submit = tasks.DownloadTaskManager.submit
        transfers = []

        def blocked_scan(targets, *, root):
            result = inspect(targets, root=root)
            loop.call_soon_threadsafe(scanning.set)
            assert release.wait(10)
            return result

        async def observed_submit(self, binding):
            submitting.set_result((self, asyncio.current_task()))
            try:
                return await submit(self, binding)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        async def transfer(self, task, context):
            transfers.append(task.volume.id)
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)
        async with running(*service_args) as url:
            with monkeypatch.context() as patch:
                patch.setattr(tasks, "_inspect", blocked_scan)
                patch.setattr(tasks.DownloadTaskManager, "submit", observed_submit)
                try:
                    await _disconnect(service_args[0], version, "submit_download", SELECTION, scanning)
                    manager, request = submitting.result()
                    # 线程仍在扫描时，请求必须已收到取消，不能先放行扫描再与断连竞速。
                    async with asyncio.timeout(5):
                        while not request.cancelling():
                            await asyncio.sleep(0.01)
                    assert manager._preparing and not manager._records and not request.done()
                finally:
                    release.set()
                await asyncio.wait_for(cancelled.wait(), 5)
            assert not manager._preparing and not manager._records and not manager._history
            assert not manager._targets and not manager._workers and manager._pool is None and not transfers
            async with connect(url) as client:
                receipt = (await call(client, "submit_download", SELECTION))["data"]
                assert not receipt["skipped"] and len(receipt["tasks"]) == 2
                final = await _terminal(client, receipt["batch_id"])
                assert final["summary"]["completed"] == 2 and transfers == ["01", "02"]

    asyncio.run(asyncio.wait_for(exercise(), 25))


@pytest.mark.parametrize("name", ["submit_download", "get_progress"])
def test_disconnect_before_reply_never_cancels_accepted_work(service_args, download_site, monkeypatch, version, name):
    async def exercise():
        started, release = asyncio.Event(), asyncio.Event()
        paused, resume, disconnected = asyncio.Event(), asyncio.Event(), asyncio.Event()
        transfers, interrupted, replies = [], [], []
        module = submission if name == "submit_download" else progress
        handler = getattr(module, name)

        async def pause_first_reply(ctx, args):
            # 保留真实处理器和调度；仅在首次成功返回到 SDK 之前插入门控。
            result = await handler(ctx, args)
            if not paused.is_set():
                replies.append(result)
                paused.set()
                try:
                    await resume.wait()
                except asyncio.CancelledError:
                    disconnected.set()
                    raise
            return result

        async def transfer(self, task, context):
            transfers.append(task.volume.id)
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                interrupted.append(task.volume.id)
                raise
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(module, name, pause_first_reply)
        monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)
        async with running(*service_args) as url:
            try:
                if name == "get_progress":
                    async with connect(url) as owner:
                        receipt = (await call(owner, "submit_download", SELECTION))["data"]
                    await started.wait()
                    arguments = {"batch_id": receipt["batch_id"]}
                else:
                    arguments = SELECTION
                await _disconnect(service_args[0], version, name, arguments, paused)
                await asyncio.wait_for(disconnected.wait(), 5)
                await started.wait()
                assert not interrupted and transfers == ["01"]

                async with connect(url) as other:
                    if name == "submit_download":
                        # 假设提交者丢失了整个回执：只从重复项找回原 ID，不解析或猜测 ID。
                        duplicate = (await call(other, name, SELECTION))["data"]
                        assert duplicate["state"] == "succeeded" and not duplicate["tasks"]
                        skipped = duplicate["skipped"]
                        assert len(skipped) == 2 and all(item["skip_reason"] == "duplicate" for item in skipped)
                        batch_id = skipped[0]["original_batch_id"]
                        assert batch_id == skipped[1]["original_batch_id"] == replies[0]["batch_id"] != duplicate["batch_id"]
                        assert [s["original_task_id"] for s in skipped] == [t["task_id"] for t in replies[0]["tasks"]]
                    else:
                        batch_id = arguments["batch_id"]
                        assert replies[0]["batch_id"] == batch_id and replies[0]["state"] == "running"

                    query = {"batch_id": batch_id}
                    active = (await call(other, "get_progress", query))["data"]
                    assert active["state"] == "running" and [t["state"] for t in active["tasks"]] == ["running", "queued"]
                    if name == "submit_download":
                        release.set()
                        final = await _terminal(other, batch_id)
                        assert final["state"] == "succeeded" and final["summary"]["completed"] == 2
                        assert transfers == ["01", "02"] and not interrupted
                        # 模拟传输不写文件。原批结束后重提不会复用该批或保证幂等。
                        retried = (await call(other, name, SELECTION))["data"]
                        assert retried["batch_id"] != batch_id and not retried["skipped"]
                        assert (await _terminal(other, retried["batch_id"]))["state"] == "succeeded"
                        assert transfers == ["01", "02", "01", "02"]
                    else:
                        await call(other, "cancel_batch", query)
                        final = await _terminal(other, batch_id)
                        assert final["state"] == "cancelled" and final["summary"]["cancelled"] == 2
                        assert transfers == interrupted == ["01"]
            finally:
                resume.set()
                release.set()

    asyncio.run(asyncio.wait_for(exercise(), 25))
