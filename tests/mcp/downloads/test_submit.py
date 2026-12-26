"""真实回环接收：调用之间不沿用详情、余额、文件判断或执行权。"""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from kmdr.engine import ReferViaDownloader, VolumeResult, VolumeState
from tests.mcp.support import call, connect, running


def test_direct_receipt_before_blocked_transfer_finishes(service_args, download_site, monkeypatch):
    async def exercise():
        started = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()
        observed = []

        async def transfer(self, task, context):
            observed.append(task)
            started.set()
            await release.wait()
            finished.set()
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)
        args = {"book_url": download_site.book.url, "volume_ids": ["02"]}
        async with running(*service_args) as url, connect(url) as client:
            try:
                payload = await asyncio.wait_for(call(client, "submit_download", args), 5)
                await asyncio.wait_for(started.wait(), 5)
                assert not finished.is_set() and len(download_site.pages) == 1
                data = payload["data"]
                assert data["batch_id"] == observed[0].batch_id and data["state"] == "queued"
                assert data["summary"] == {"selected": 1, "completed": 0, "skipped": 0, "failed": 0, "cancelled": 0}
                assert data["skipped"] == [] and data["target_dir"] == download_site.book.name
                (task,) = data["tasks"]
                assert task["task_id"] == observed[0].task_id and task["batch_id"] == data["batch_id"]
                assert task["state"] == "queued" and task["phase"] == "waiting" and task["result"] is None
                assert task["completed_bytes"] == 0 and task["total_bytes"] is None
                assert task["volume"]["id"] == "02" and task["filename"] == download_site.target("02").name
                assert service_args[0].dest not in str(payload) and "alpha" not in str(payload)
            finally:
                release.set()
            await asyncio.wait_for(finished.wait(), 5)

    asyncio.run(exercise())


def test_preview_cannot_fix_details_files_or_quota(service_args, download_site, monkeypatch):
    asked = Mock(side_effect=AssertionError("余额不足时不得询问"))
    monkeypatch.setattr("builtins.input", asked)

    async def exercise():
        executed = asyncio.get_running_loop().create_future()

        async def transfer(self, task, context):
            executed.set_result(task.volume.id)
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)
        args = {"book_url": download_site.book.url, "volume_ids": ["01", "02"]}
        async with running(*service_args) as url, connect(url) as client:
            preview = (await call(client, "plan_download", args))["data"]
            assert preview["summary"] == {"selected": 2, "pending": 2, "skipped": 0}
            assert not preview["check"]["insufficient"] and preview["check"]["available_mb"] == 200
            target = download_site.target("01")
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(b"exists")
            first, second, third = download_site.volumes
            download_site.volumes = first, replace(second, pages=second.pages + 1), third
            download_site.balances["alpha"] = 1
            payload = await call(client, "submit_download", args)
            assert len(download_site.pages) == 2 and download_site.profiles == ["alpha", "alpha"]
            assert [w["code"] for w in payload["warnings"]].count("INSUFFICIENT") == 1
            data = payload["data"]
            assert data["batch_id"] and data["state"] == "queued"
            assert data["summary"] == {"selected": 2, "completed": 0, "skipped": 1, "failed": 0, "cancelled": 0}
            (skipped,) = data["skipped"]
            assert skipped["volume"]["id"] == "01" and skipped["skip_reason"] == "exists"
            (task,) = data["tasks"]
            assert task["volume"]["id"] == "02" and task["volume"]["pages"] == second.pages + 1
            assert await asyncio.wait_for(executed, 5) == "02"
            assert target.read_bytes() == b"exists"
        asked.assert_not_called()

    asyncio.run(exercise())


def test_receipt_uses_atomic_admission_not_plan_view(service_args, download_site, monkeypatch):
    submit = ReferViaDownloader.submit
    pending = []
    target = download_site.target("01")

    async def submit_after_file_arrived(self, plan):
        pending.extend(volume.id for volume in plan.view.pending)
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"received")
        return await submit(self, plan)

    monkeypatch.setattr(ReferViaDownloader, "submit", submit_after_file_arrived)
    transfer = AsyncMock()
    monkeypatch.setattr(ReferViaDownloader, "_download_volume", transfer)

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            args = {"book_url": download_site.book.url, "volume_ids": ["01"]}
            data = (await call(client, "submit_download", args))["data"]
            assert pending == ["01"] and data["state"] == "succeeded" and data["batch_id"]
            assert data["tasks"] == [] and data["skipped"][0]["skip_reason"] == "exists"
            assert target.read_bytes() == b"received"
        transfer.assert_not_awaited()

    asyncio.run(exercise())


def test_reject_forged_plan_before_preparation(service_args, download_site, monkeypatch):
    submit = AsyncMock()
    monkeypatch.setattr(ReferViaDownloader, "submit", submit)

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            args = {"book_url": download_site.book.url, "volume_ids": ["01"]}
            for key, value in (("plan", {"pending": []}), ("plan_id", "fake"), ("execution", {}), ("estimate_mb", 0)):
                await call(client, "submit_download", {**args, key: value}, error=41)
        assert download_site.pages == download_site.profiles == []
        submit.assert_not_awaited()

    asyncio.run(exercise())
