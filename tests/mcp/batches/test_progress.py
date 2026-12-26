"""从另一客户端查询共享调度器的快照；传输由可控的内存执行器替代。"""

import asyncio
from dataclasses import replace

import pytest

from kmdr.engine import BusinessError, Notice, ReferViaDownloader, VolumeResult, VolumeState
from tests.mcp.support import call, connect, running


async def _progress(client, **identifier):
    payload = await call(client, "get_progress", identifier)
    assert all(marker not in repr(payload) for marker in ("fixture-private", "alpha", "beta"))
    return payload


def test_task_phase_unknown_total_and_final_result(service_args, download_site, monkeypatch):
    async def exercise():
        started = asyncio.get_running_loop().create_future()
        merge, merging, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def transfer(self, task, context):
            context.report("downloading", 4, None)
            context.warn(Notice.SAVE_FAILED)
            started.set_result(self)
            await merge.wait()
            context.report("merging", 10, 10)
            merging.set()
            await finish.wait()
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)
        async with running(*service_args) as url:
            async with connect(url) as submitter:
                args = {"book_url": download_site.book.url, "volume_ids": ["02"]}
                receipt = (await call(submitter, "submit_download", args))["data"]
            downloader = await started
            batch_id = receipt["batch_id"]
            task_id = receipt["tasks"][0]["task_id"]
            async with connect(url) as reader:
                try:
                    for invalid in ({}, {"batch_id": " "}, {"task_id": ""}, {"batch_id": batch_id, "task_id": task_id}):
                        await call(reader, "get_progress", invalid, error=41)
                    for swapped in ({"task_id": batch_id}, {"batch_id": task_id}):
                        await call(reader, "get_progress", swapped, error=49)
                    task = (await _progress(reader, task_id=task_id))["data"]
                    assert task["task_id"] == task_id and task["batch_id"] == batch_id
                    assert task["state"] == "running" and task["phase"] == "downloading"
                    assert task["completed_bytes"] == 4 and task["total_bytes"] is None and task["result"] is None
                    assert task["filename"] == download_site.target("02").name
                    batch = await _progress(reader, batch_id=batch_id)
                    assert batch["data"]["tasks"] == [task] and batch["data"]["result"] is None
                    assert [warning["code"] for warning in batch["warnings"]] == ["SAVE_FAILED"]
                    merge.set()
                    await merging.wait()
                    task = (await _progress(reader, task_id=task_id))["data"]
                    assert task["state"] == "running" and task["phase"] == "merging" and task["result"] is None
                    assert task["completed_bytes"] == task["total_bytes"] == 10
                finally:
                    merge.set()
                    finish.set()
                await downloader.wait(batch_id)
                task = await _progress(reader, task_id=task_id)
                assert task["data"]["result"]["state"] == task["data"]["state"] == "completed"
                assert task["data"]["result"]["warnings"] == task["warnings"] == batch["warnings"]
                assert download_site.profiles == ["alpha"] and download_site.pages == [download_site.book.url]

    asyncio.run(asyncio.wait_for(exercise(), 15))


@pytest.mark.parametrize("code", [21, 51])
def test_failed_batch_is_a_successful_query(service_args, download_site, monkeypatch, code):
    # 一卷已存在，单消费者顺序完成第二卷、失败第三卷、撤销未执行的第四卷。
    first = download_site.target("01")
    first.parent.mkdir()
    first.write_bytes(b"existing")
    download_site.volumes += (replace(download_site.volumes[-1], id="04", index=4, name="第四卷"),)
    executed = []

    async def exercise():
        failing = asyncio.get_running_loop().create_future()

        async def transfer(self, task, context):
            executed.append(task.volume.id)
            if task.volume.id == "03":
                context.warn(Notice.REFRESH_FAILED)
                failing.set_result(self)
                raise BusinessError(code, diagnostic="FILE_REQUEST_FAILED") from OSError("fixture-private")
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)
        async with running(*service_args) as url, connect(url) as client:
            args = {"book_url": download_site.book.url, "filters": {"type": "all"}}
            receipt = (await call(client, "submit_download", args))["data"]
            batch_id = receipt["batch_id"]
            downloader = await failing
            await downloader.wait(batch_id)
            data = (await _progress(client, batch_id=batch_id))["data"]
            assert data["batch_id"] == batch_id and data["state"] == "failed"
            assert data["summary"] == {"selected": 4, "completed": 1, "skipped": 1, "failed": 1, "cancelled": 1}
            assert data["skipped"] == receipt["skipped"] and data["skipped"][0]["skip_reason"] == "exists"
            failure = data["result"]["first_failure"]
            assert failure["code"] == code
            if code == 21:
                assert "kmdr login" in failure["hint"]
            else:
                assert failure["diagnostic"] == "FILE_REQUEST_FAILED"
            volumes = {row["volume"]["id"]: row for row in data["result"]["volumes"]}
            assert {key: row["state"] for key, row in volumes.items()} == {"01": "skipped", "02": "completed", "03": "failed", "04": "cancelled"}
            assert volumes["03"]["error"] == failure and volumes["03"]["warnings"][0]["code"] == "REFRESH_FAILED"
            assert [key for key, row in volumes.items() if row["cancelled_by_failure"]] == ["04"]
            assert len(data["tasks"]) == 3
            for task in data["tasks"]:
                assert (await _progress(client, task_id=task["task_id"]))["data"] == task
                assert task["result"] == volumes[task["volume"]["id"]]
            assert executed == ["02", "03"] and download_site.profiles == ["alpha"]

    asyncio.run(asyncio.wait_for(exercise(), 15))
