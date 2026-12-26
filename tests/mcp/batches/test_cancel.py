"""通过独立客户端取消整批任务，真实调度、历史保留与跨批去重均不打桩。"""

import asyncio
import json

from kmdr.engine import Notice, ReferViaDownloader, VolumeResult, VolumeState
from tests.mcp.support import call, connect, running


async def _submit(client, *ids):
    return (await call(client, "submit_download", {"book_url": "/c/A.htm", "volume_ids": list(ids)}))["data"]


async def _snapshot(client, batch, *, cancel=False):
    name = "cancel_batch" if cancel else "get_progress"
    return (await call(client, name, {"batch_id": batch["batch_id"]}))["data"]


async def _terminal(client, batch):
    while True:
        snapshot = await _snapshot(client, batch)
        if snapshot["state"] in ("cancelled", "succeeded", "failed"):
            return snapshot
        await asyncio.sleep(0.05)


def test_cancel_while_cleaning_preserves_original_owner(service_args, download_site, monkeypatch):
    config = json.loads(download_site.config.read_bytes())
    config["option"]["num_workers"] = 2
    download_site.config.write_text(json.dumps(config), encoding="ascii")

    async def exercise():
        started = {key: asyncio.Event() for key in ("01", "02", "03")}
        release = asyncio.Event()
        cleaning = asyncio.Event()
        cleaned = asyncio.Event()
        cancelled = []

        async def transfer(self, task, context):
            if task.volume.id == "02":
                context.warn(Notice.REFRESH_FAILED)
            started[task.volume.id].set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.append(task.volume.id)
                cleaning.set()
                await cleaned.wait()
                raise
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)
        async with running(*service_args) as url, connect(url) as owner, connect(url) as other:
            try:
                first = await _submit(owner, "01")
                await started["01"].wait()
                # 第二批的一卷重复、一卷活动、一卷排队；两个执行名额均被占用。
                second = await _submit(owner, "01", "02", "03")
                await started["02"].wait()
                (duplicate,) = second["skipped"]
                assert duplicate["skip_reason"] == "duplicate"
                assert duplicate["original_task_id"] == first["tasks"][0]["task_id"]
                assert duplicate["original_batch_id"] == first["batch_id"] != second["batch_id"]

                request = {"batch_id": second["batch_id"]}
                accepted = await asyncio.wait_for(call(other, "cancel_batch", request), 5)
                assert [item["code"] for item in accepted["warnings"]] == ["REFRESH_FAILED"]
                stopping = accepted["data"]
                await cleaning.wait()
                assert stopping["state"] == "stopping" and stopping["result"] is None
                assert stopping["summary"] == {"selected": 3, "completed": 0, "skipped": 1, "failed": 0, "cancelled": 1}
                assert [task["state"] for task in stopping["tasks"]] == ["running", "cancelled"]
                assert await _snapshot(owner, second, cancel=True) == stopping
                assert await call(owner, "get_progress", request) == accepted
                assert (await _snapshot(other, first))["state"] == "running"

                cleaned.set()
                final = await _terminal(owner, second)
                assert final["state"] == "cancelled" and final["summary"]["cancelled"] == 2
                assert final["skipped"] == [duplicate] and final["result"]["first_failure"] is None
                assert all(not item["cancelled_by_failure"] for item in final["result"]["volumes"])
                assert await _snapshot(other, second, cancel=True) == final
                assert cancelled == ["02"] and not started["03"].is_set()
                assert (await _snapshot(owner, first))["state"] == "running"
                release.set()
                success = await _terminal(other, first)
                assert success["state"] == "succeeded" and success["summary"]["completed"] == 1
                assert await _snapshot(other, first, cancel=True) == success
            finally:
                cleaned.set()
                release.set()

    asyncio.run(asyncio.wait_for(exercise(), 20))


def test_task_id_never_cancels_its_batch(service_args, download_site, monkeypatch):
    async def exercise():
        started = asyncio.Event()
        release = asyncio.Event()

        async def transfer(self, task, context):
            started.set()
            await release.wait()
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)
        async with running(*service_args) as url, connect(url) as client:
            try:
                batch = await _submit(client, "01", "02")
                await started.wait()
                task_id = batch["tasks"][0]["task_id"]
                await call(client, "cancel_batch", {"task_id": task_id}, error=41)
                await call(client, "cancel_batch", {"batch_id": batch["batch_id"], "task_id": task_id}, error=41)
                await call(client, "cancel_batch", {"batch_id": task_id}, error=49)
                assert (await _snapshot(client, batch))["state"] == "running"
            finally:
                release.set()
            final = await _terminal(client, batch)
            assert final["state"] == "succeeded" and final["summary"]["completed"] == 2

    asyncio.run(asyncio.wait_for(exercise(), 20))
