"""通过真实 SDK 和回环服务核对接收边界，不执行真实传输。"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from kmdr import engine as api
from kmdr.engine._scheduling import tasks
from kmdr.frontend.mcp.http import server
from tests.mcp.support import call, connect, running


@pytest.fixture
def admission(download_site, monkeypatch):
    """仅缩小队列、阻塞实际卷执行；保留真实登录、规划、调度及历史记录。"""
    probe = SimpleNamespace(started=[], site=download_site, running=asyncio.Event(), release=asyncio.Event())

    def create(**kwargs):
        probe.engine = api.KmdrEngine(queue_size=1, **kwargs)
        return probe.engine

    async def blocked(self, task, context):
        probe.started.append(task.volume.id)
        probe.running.set()
        await probe.release.wait()
        return api.VolumeResult(task.volume, api.VolumeState.COMPLETED, task.task_id)

    monkeypatch.setattr(server, "KmdrEngine", create)
    monkeypatch.setattr(api.ReferViaDownloader, "_download_volume", blocked)
    return probe


def _selection(*ids):
    return {"book_url": "/c/A.htm", "volume_ids": list(ids)}


def _empty(manager):
    assert not manager._records and not manager._history and not manager._targets
    assert not manager._preparing and manager._pool is None and not manager._workers


def test_documented_preview_and_receipt_count_different_things(service_args, admission):
    admission.site.balances["alpha"] = 4
    first = admission.site.target("01")
    first.parent.mkdir()
    first.write_bytes(b"existing")

    async def run():
        async with running(*service_args) as url, connect(url) as client:
            arguments = _selection("01", "02")
            preview = (await call(client, "plan_download", arguments))["data"]
            assert preview["target_dir"] == "测试书" and preview["summary"] == {"selected": 2, "pending": 1, "skipped": 1}
            assert preview["estimate_mb"] == 3
            assert preview["check"] == {"required_mb": 5, "available_mb": 4, "quota_known": True, "insufficient": True}
            assert not admission.started and "batch_id" not in preview
            try:
                receipt = (await call(client, "submit_download", arguments))["data"]
                assert receipt["batch_id"] and receipt["state"] == "queued" and receipt["target_dir"] == "测试书"
                assert receipt["summary"] == {"selected": 2, "completed": 0, "skipped": 1, "failed": 0, "cancelled": 0}
                assert [item["volume"]["id"] for item in receipt["tasks"]] == ["02"]
                assert [item["volume"]["id"] for item in receipt["skipped"]] == ["01"]
            finally:
                admission.release.set()

    asyncio.run(asyncio.wait_for(run(), 20))


@pytest.mark.parametrize("arguments", [_selection(), {"book_url": "/c/A.htm", "filters": {"indices": [999]}}])
def test_empty_selection_has_no_batch_or_task(service_args, admission, arguments):
    async def run():
        async with running(*service_args) as url, connect(url) as client:
            preview = (await call(client, "plan_download", arguments))["data"]
            assert preview["summary"] == {"selected": 0, "pending": 0, "skipped": 0}
            assert preview["estimate_mb"] == preview["check"]["required_mb"] == 0 and "batch_id" not in preview
            receipt = (await call(client, "submit_download", arguments))["data"]
            assert receipt["batch_id"] is receipt["state"] is None
            assert receipt["tasks"] == receipt["skipped"] == []
            assert receipt["summary"] == {"selected": 0, "completed": 0, "skipped": 0, "failed": 0, "cancelled": 0}
            _empty(admission.engine._context.downloads())
            assert not admission.started

    asyncio.run(asyncio.wait_for(run(), 20))


def test_all_existing_is_a_new_terminal_batch_each_time(service_args, admission):
    for key in ("01", "02"):
        path = admission.site.target(key)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"existing")

    async def run():
        async with running(*service_args) as url, connect(url) as client:
            arguments = _selection("01", "02")
            preview = (await call(client, "plan_download", arguments))["data"]
            assert preview["summary"] == {"selected": 2, "pending": 0, "skipped": 2}
            assert preview["estimate_mb"] == 0 and preview["check"]["required_mb"] == 5
            assert [v["id"] for v in preview["skipped"]] == ["01", "02"] and "batch_id" not in preview
            batches = set()
            for _ in range(2):
                receipt = (await call(client, "submit_download", arguments))["data"]
                assert receipt["batch_id"] and receipt["state"] == "succeeded" and receipt["tasks"] == []
                assert receipt["summary"] == {"selected": 2, "completed": 0, "skipped": 2, "failed": 0, "cancelled": 0}
                assert [item["volume"]["id"] for item in receipt["skipped"]] == ["01", "02"]
                for item in receipt["skipped"]:
                    assert item["skip_reason"] == "exists" and item["original_task_id"] is item["original_batch_id"] is None
                batches.add(receipt["batch_id"])
            manager = admission.engine._context.downloads()
            assert len(batches) == 2 and set(manager._records) == batches and not manager._targets and not admission.started

    asyncio.run(asyncio.wait_for(run(), 20))


@pytest.mark.parametrize("fault,code", [("prepare", 11), ("too-large", 47), ("conflict", 48)])
def test_whole_submission_rejected_without_record(service_args, admission, monkeypatch, fault, code):
    def fail(*args, **kwargs):
        raise OSError("private-fixture-path")

    async def run():
        async with running(*service_args) as url, connect(url) as client:
            with monkeypatch.context() as patch:
                if fault == "prepare":
                    patch.setattr(tasks, "_inspect", fail)
                elif fault == "conflict":
                    first, second, _ = admission.site.volumes
                    patch.setattr(admission.site, "volumes", (first, replace(second, name=first.name)))
                response = await call(client, "submit_download", _selection("01", "02"), error=code)
            assert all(marker not in repr(response) for marker in ("private-fixture-path", "fixture-private", "batch_id", "task_id"))
            error = response["error"]
            if code == 47:
                assert (error["kind"], error["required"], error["available"]) == ("BATCH_TOO_LARGE", 2, 1)
            _empty(admission.engine._context.downloads())
            assert not admission.started
            # 首卷在拒绝后仍可独立提交，不能成为此前请求的重复项。
            admission.release.set()
            accepted = (await call(client, "submit_download", _selection("01")))["data"]
            assert not accepted["skipped"] and len(accepted["tasks"]) == 1
            result = await asyncio.wait_for(admission.engine.get(api.ReferViaDownloader).wait(accepted["batch_id"]), 5)
            assert result.summary.completed == 1 and admission.started == ["01"]

    asyncio.run(asyncio.wait_for(run(), 20))


def test_active_duplicate_and_temporary_capacity_do_not_transfer_ownership(service_args, admission):
    async def run():
        async with running(*service_args) as url, connect(url) as client:
            first = (await call(client, "submit_download", _selection("01")))["data"]
            await asyncio.wait_for(admission.running.wait(), 5)
            assert first["state"] == "queued" and not first["skipped"]
            original = first["tasks"][0]
            try:
                # 一卷执行、一卷排队，剩余等待容量为零。活动重复不需要新名额。
                queued = (await call(client, "submit_download", _selection("02")))["data"]
                duplicate = (await call(client, "submit_download", _selection("01")))["data"]
                assert duplicate["state"] == "succeeded" and not duplicate["tasks"]
                assert duplicate["summary"]["skipped"] == 1 and duplicate["summary"]["completed"] == 0
                (skip,) = duplicate["skipped"]
                assert skip["skip_reason"] == "duplicate" and skip["volume"]["id"] == "01"
                assert skip["original_task_id"] == original["task_id"]
                assert skip["original_batch_id"] == original["batch_id"] == first["batch_id"] != duplicate["batch_id"]
                rejected = await call(client, "submit_download", _selection("01", "03"), error=47)
                error = rejected["error"]
                assert (error["kind"], error["required"], error["available"]) == ("TEMPORARILY_FULL", 1, 0)
                manager = admission.engine._context.downloads()
                assert set(manager._records) == {first["batch_id"], queued["batch_id"], duplicate["batch_id"]}
                assert len(manager._targets) == 2 and len(manager._pool.waiting) == 1 and not manager._preparing
                assert admission.started == ["01"]
            finally:
                admission.release.set()
            downloader = admission.engine.get(api.ReferViaDownloader)
            for batch in (first, queued):
                result = await asyncio.wait_for(downloader.wait(batch["batch_id"]), 5)
                assert result.summary.completed == 1
            assert admission.started == ["01", "02"] and not manager._targets

    asyncio.run(asyncio.wait_for(run(), 20))
