"""卷协程和请求名额各自有界；显式取消、真实失败和已完成的发布分开结算。"""

import asyncio
from contextvars import ContextVar
from types import SimpleNamespace

import pytest

from kmdr import engine as api
from kmdr.engine._site import mirrors


@pytest.mark.parametrize(
    "implementation",
    [api.ReferViaDownloader, api.DirectDownloader, api.FailoverReferViaDownloader, api.FailoverDirectDownloader],
)
def test_real_strategy_reserves_only_running_volume_and_releases_on_cancel(scenario, monkeypatch, implementation):
    async def check():
        started = asyncio.Event()

        async def site(*args, **kwargs):
            return SimpleNamespace(origin="https://kxx.moe", credential_gateway=object)

        async def block_session(*args):
            started.set()
            await asyncio.Future()

        async with scenario(queue_size=2) as scope:
            context = scope.engine._context
            monkeypatch.setattr(mirrors, "select_site", site)
            monkeypatch.setattr(context, "session", block_session)
            strategy = scope.engine.get(implementation)
            pool = await context.pool()
            plan = await scope.plan("ab", via=strategy, size=1.0)
            assert pool.reserved(scope.account) == 0
            accepted = await scope.second.submit(plan)
            assert pool.reserved(scope.account) == 0
            await started.wait()
            assert pool.reserved(scope.account) == int(strategy.use_pool)
            assert strategy.get_batch(accepted.batch_id).tasks[1].state is api.VolumeState.QUEUED
            duplicate = await scope.first.submit(plan)
            assert [item.original_batch_id for item in duplicate.skipped] == [accepted.batch_id] * 2
            assert (await strategy.cancel_batch(duplicate.batch_id)).state is api.BatchState.SUCCEEDED
            assert (await scope.first.cancel_batch(accepted.batch_id)).state is api.BatchState.STOPPING
            final = await strategy.wait(accepted.batch_id)
            assert final.summary == api.BatchSummary(2, cancelled=2)
            assert pool.reserved(scope.account) == 0 and not scope.calls

    asyncio.run(asyncio.wait_for(check(), 10))


@pytest.mark.parametrize("limit", [1, 3])
def test_shared_workers_and_actual_request_slots(scenario, limit):
    async def check():
        implicit = ContextVar("request", default=None)
        implicit.set("private")
        active = peak = volumes = volume_peak = 0
        reached, release = asyncio.Event(), asyncio.Event()
        semaphores = set()

        async def request(context):
            nonlocal active, peak
            async with context.request_slots:
                active += 1
                peak = max(peak, active)
                if active == limit:
                    reached.set()
                await release.wait()
                await asyncio.sleep(0)
                active -= 1

        async def run(task, context):
            nonlocal volumes, volume_peak
            assert implicit.get() is None
            assert context.account is task.account is scope.account
            semaphores.add(context.request_slots)
            volumes += 1
            volume_peak = max(volume_peak, volumes)
            await asyncio.gather(*(request(context) for _ in range(5 if task.volume.id in "ac" else 1)))
            volumes -= 1

        async with scenario(run, num_workers=limit) as scope:
            plans = [await scope.plan(key, via=scope.first if i % 2 else scope.second, retry=i) for i, key in enumerate("abcdef")]
            manager = scope.engine._context.downloads()
            assert manager._pool is None
            receipts = await asyncio.gather(*(scope.first.submit(plan) for plan in plans))
            await reached.wait()
            assert len(manager._workers) == limit and len(manager._pool.waiting) == 6 - limit
            release.set()
            results = await asyncio.gather(*(scope.second.wait(receipt.batch_id) for receipt in receipts))
            assert all(r.state is api.BatchState.SUCCEEDED for r in results)
            assert peak == limit and volume_peak <= limit and len(semaphores) == 1
            assert sorted(scope.calls) == sorted(("first" if i % 2 else "second", key, i) for i, key in enumerate("abcdef"))

    asyncio.run(asyncio.wait_for(check(), 10))


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_cleanup_notice_preserves_original_result_and_first_failure(scenario, outcome):
    async def check():
        started = asyncio.Event()

        async def run(task, context):
            try:
                started.set()
                if outcome == "failure":
                    raise api.BusinessError(53)
                if outcome == "cancel":
                    await asyncio.Future()
            finally:
                context.warn(api.Notice.SAVE_FAILED)
                context.warn(api.Notice.SAVE_FAILED)

        async with scenario(run) as scope:
            d = scope.first
            bid = (await d.submit(await scope.plan("a"))).batch_id
            await started.wait()
            if outcome == "cancel":
                await d.cancel_batch(bid)
            result = await d.wait(bid)
            assert result.warnings == result.volumes[0].warnings == (api.Notice.SAVE_FAILED,)
            assert d.get_batch(bid).result == result
            assert (
                result.state is {"success": api.BatchState.SUCCEEDED, "failure": api.BatchState.FAILED, "cancel": api.BatchState.CANCELLED}[outcome]
            )
            assert result.first_failure == (api.BusinessError(53).info if outcome == "failure" else None)

    asyncio.run(asyncio.wait_for(check(), 10))


@pytest.mark.parametrize("kind, code", [("unexpected", 50), ("business", 51), ("double", 51)])
def test_failure_before_progress_stops_only_this_batch(scenario, kind, code):
    async def check():
        third, cleanup, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def run(task, context):
            if task.volume.id == "b":
                await third.wait()
                if kind == "unexpected":
                    raise RuntimeError("fixture-private")
                raise api.BusinessError(51)
            if task.volume.id == "c":
                third.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    context.report("failed", 3, 4)
                    cleanup.set()
                    await release.wait()
                    if kind == "double":
                        raise api.BusinessError(21) from None
                    raise

        async with scenario(run, num_workers=2) as scope:
            first, second = scope.first, scope.second
            receipt = await first.submit(await scope.plan("abcd"))
            bid = receipt.batch_id
            await cleanup.wait()
            try:
                assert (await second.cancel_batch(bid)).state is api.BatchState.STOPPING
                other = await second.submit(await scope.plan("z", via=second))
                assert (await first.wait(other.batch_id)).state is api.BatchState.SUCCEEDED
                assert first.get_batch(bid).result is None
            finally:
                release.set()
            result = await second.wait(bid)
            assert result.state is api.BatchState.FAILED and result.first_failure.code == code
            assert "fixture-private" not in repr(result)
            assert (await first.wait(bid)) == first.get_batch(bid).result == result
            assert result.summary == (api.BatchSummary(4, 1, 0, 2, 1) if kind == "double" else api.BatchSummary(4, 1, 0, 1, 2))
            assert [item.volume.id for item in result.volumes if item.cancelled_by_failure] == (["d"] if kind == "double" else ["c", "d"])
            assert not any(key == "d" for _, key, _ in scope.calls)

    asyncio.run(asyncio.wait_for(check(), 10))


@pytest.mark.parametrize("phase", ["downloading", "merging", "publishing"])
def test_cancel_releases_queue_not_busy_path_or_foreign_job(scenario, phase):
    async def check():
        foreign, busy, cleanup, release, other = [asyncio.Event() for _ in range(5)]

        async def run(task, context):
            if task.volume.id == "a":
                foreign.set()
                await other.wait()
            if task.volume.id == "c" and not release.is_set():
                context.report(phase, 8, 10)
                busy.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    context.report("failed", 8, 10)
                    cleanup.set()
                    await release.wait()
                    if phase != "publishing":
                        raise

        async with scenario(run, num_workers=2, queue_size=3) as scope:
            d = scope.first
            original = await d.submit(await scope.plan("a"))
            await foreign.wait()
            mixed = await d.submit(await scope.plan("abcd"))
            assert mixed.skipped[0].original_batch_id == original.batch_id
            await busy.wait()
            try:
                snapshot = await d.cancel_batch(mixed.batch_id)
                assert snapshot.state is api.BatchState.STOPPING and snapshot.summary == api.BatchSummary(4, 1, 1, 0, 1)
                await cleanup.wait()
                assert (await d.cancel_batch(mixed.batch_id)).state is api.BatchState.STOPPING
                overlap = await d.submit(await scope.plan("c"))
                assert overlap.skipped[0].original_batch_id == mixed.batch_id
                with pytest.raises(api.PathConflictError):
                    await d.submit(await scope.plan("q", names="c"))
                queued = await d.submit(await scope.plan("def"))
                assert not queued.skipped and len(queued.snapshot.tasks) == 3
                assert d.get_batch(original.batch_id).state is api.BatchState.RUNNING
            finally:
                release.set()
                other.set()
            final = await d.wait(mixed.batch_id)
            assert final.state is api.BatchState.CANCELLED and final.first_failure is None
            assert final.summary == (api.BatchSummary(4, 2, 1, 0, 1) if phase == "publishing" else api.BatchSummary(4, 1, 1, 0, 2))
            assert not any(item.cancelled_by_failure for item in final.volumes)
            assert (await d.cancel_batch(mixed.batch_id)).result == final
            for batch in (original, queued, await d.submit(await scope.plan("c"))):
                assert (await d.wait(batch.batch_id)).state is api.BatchState.SUCCEEDED

    asyncio.run(asyncio.wait_for(check(), 10))
