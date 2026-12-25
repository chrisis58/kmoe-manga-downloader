"""按需读取版本，不让限频、取消或淘汰影响独立观察。"""

import asyncio
import gc
import math
import weakref

import pytest

from kmdr import engine as api
from kmdr.engine._scheduling.progress import BatchProgress


async def unavailable(d, receipt):
    bid = receipt.batch_id
    with pytest.raises(api.RecordUnavailableError):
        d.get_batch(bid)
    with pytest.raises(api.RecordUnavailableError):
        d.get_task(receipt.snapshot.tasks[0].task_id)
    with pytest.raises(api.RecordUnavailableError):
        await d.wait(bid)
    with pytest.raises(api.RecordUnavailableError):
        await d.watch(bid).__anext__()
    with pytest.raises(api.RecordUnavailableError):
        await d.cancel_batch(bid)


def test_public_cross_strategy_api_and_restart(scenario):
    async def check():
        started = {key: asyncio.Event() for key in "ab"}
        release = asyncio.Event()

        async def run(task, context):
            started[task.volume.id].set()
            context.report("downloading", 2, None)
            await release.wait()

        before = asyncio.all_tasks()
        async with scenario(run, num_workers=2) as scope:
            first, second = scope.first, scope.second
            plan = await scope.plan("a", retry=7)
            sent = await asyncio.create_task(second.submit(plan))
            assert sent.snapshot.tasks[0].task_id == first.get_batch(sent.batch_id).tasks[0].task_id
            assert api.Notice.INSUFFICIENT in sent.warnings
            other = await first.submit(await scope.plan("b", via=second, retry=2))
            await asyncio.gather(*(event.wait() for event in started.values()))
            duplicate = await second.submit(await scope.plan("a", via=second))
            (skip,) = duplicate.skipped
            assert skip.original_batch_id == sent.batch_id
            assert first.get_task(skip.original_task_id) == second.get_task(skip.original_task_id)
            assert skip.original_task_id == sent.snapshot.tasks[0].task_id
            assert sorted(scope.calls) == [("first", "a", 7), ("second", "b", 2)]

            watch = second.watch(sent.batch_id)
            assert await watch.__anext__() == first.get_batch(sent.batch_id)
            await watch.aclose()
            waiter = asyncio.create_task(first.wait(sent.batch_id))
            survivor = asyncio.create_task(second.wait(sent.batch_id))
            await asyncio.sleep(0)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            await first.cancel_batch(other.batch_id)
            assert (await second.wait(other.batch_id)).state is api.BatchState.CANCELLED
            assert not survivor.done()
            release.set()
            result = await survivor
            assert result.state is api.BatchState.SUCCEEDED and result == (await first.wait(sent.batch_id))
            for receipt in (sent, other, duplicate):
                bid = receipt.batch_id
                final = first.get_batch(bid)
                assert second.get_batch(bid) == final and final.result == await second.wait(bid)
                assert [s async for s in first.watch(bid)] == [final]
                for task in final.tasks:
                    assert first.get_task(task.task_id) == second.get_task(task.task_id) == task
        assert asyncio.all_tasks() == before
        async with scenario() as restarted:
            current = await restarted.first.submit(await restarted.plan("a"))
            await unavailable(restarted.second, sent)
            assert (await restarted.first.wait(current.batch_id)).state is api.BatchState.SUCCEEDED

    asyncio.run(asyncio.wait_for(check(), 10))


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_observers_have_independent_clocks_and_terminal_bypasses_interval(scenario, monkeypatch, outcome):
    async def check():
        started, release = asyncio.Event(), asyncio.Event()
        reports = []

        async def run(task, context):
            if task.volume.id == "b":
                reports.append(context.report)
                started.set()
                await release.wait()
                if outcome == "failure":
                    raise api.BusinessError(51)

        async with scenario(run) as scope:
            d = scope.first
            receipt = await d.submit(await scope.plan("ab"))
            bid = receipt.batch_id
            await started.wait()
            for invalid in (True, False, -1, math.inf, -math.inf, math.nan, "0", None, 10**400):
                reader = d.watch(bid, min_interval=invalid)
                with pytest.raises(api.BusinessError) as error:
                    await reader.__anext__()
                assert (error.value.code, error.value.diagnostic) == (41, "min_interval")

            loop = asyncio.get_running_loop()
            clock = loop.time
            elapsed = 0
            monkeypatch.setattr(loop, "time", lambda: clock() + elapsed)
            fast = scope.second.watch(bid, min_interval=0)
            slow = d.watch(bid, min_interval=5)
            paused = d.watch(bid, min_interval=1000)
            current = d.get_batch(bid)
            assert current.summary.completed == 1
            for stream in (fast, slow, paused):
                assert await stream.__anext__() == current
            read = asyncio.create_task(fast.__anext__())
            throttled = asyncio.create_task(slow.__anext__())
            waiter = asyncio.create_task(d.wait(bid))
            await asyncio.sleep(0)
            assert not read.done() and not throttled.done()
            reports[0]("downloading", 1, 100)
            assert (await read).tasks[-1].completed_bytes == 1

            cancelled = d.watch(bid, min_interval=0)
            await cancelled.__anext__()
            blocked = asyncio.create_task(cancelled.__anext__())
            await asyncio.sleep(0)
            blocked.cancel()
            with pytest.raises(asyncio.CancelledError):
                await blocked
            progress = scope.engine._context.downloads()._records[bid].progress
            assert not progress._changed._waiters
            snapshots = []
            snapshot = BatchProgress.snapshot

            def count(batch):
                snapshots.append(batch)
                return snapshot(batch)

            with monkeypatch.context() as patch:
                patch.setattr(BatchProgress, "snapshot", count)
                for completed in range(2, 100):
                    reports[0]("downloading", completed, 100)
                await asyncio.sleep(0)
                assert not snapshots and not throttled.done()
            assert (await fast.__anext__()).tasks[-1].completed_bytes == 99
            elapsed += 6
            assert (await asyncio.wait_for(throttled, 1)).tasks[-1].completed_bytes == 99
            terminal = asyncio.create_task(slow.__anext__())
            reports[0]("downloading", 100, 100)
            await asyncio.sleep(0)
            assert not terminal.done()
            if outcome == "cancel":
                await scope.second.cancel_batch(bid)
            else:
                release.set()
            final = await asyncio.wait_for(terminal, 1)
            assert final == d.get_batch(bid) and final.result == await waiter
            assert final.state is {"success": api.BatchState.SUCCEEDED, "failure": api.BatchState.FAILED, "cancel": api.BatchState.CANCELLED}[outcome]
            assert [s async for s in fast] == [s async for s in paused] == [final]
            assert [s async for s in slow] == [] and [s async for s in d.watch(bid)] == [final]
            assert not progress._finished._waiters

    asyncio.run(asyncio.wait_for(check(), 20))


def test_feedback_coalesces_without_replaying_events_or_losing_notices(scenario):
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()
        contexts = []

        async def run(task, context):
            contexts.append(context)
            context.report("downloading", 10, 40)
            entered.set()
            await release.wait()

        async with scenario(run) as scope:
            d = scope.first
            bid = (await d.submit(await scope.plan("a"))).batch_id
            await entered.wait()
            (context,) = contexts
            slow = d.watch(bid, min_interval=3600)
            fast = d.watch(bid, min_interval=0)
            first = await slow.__anext__()
            assert first == await fast.__anext__()
            (task,) = first.tasks
            waiting = asyncio.create_task(fast.__anext__())
            await asyncio.sleep(0)
            context.warn(api.Notice.ACCOUNT_EXPIRED)
            current = await waiting
            assert current.tasks[0].notices == (api.Notice.ACCOUNT_EXPIRED,)
            assert not task.notices and not current.tasks[0].result

            waiting = asyncio.create_task(fast.__anext__())
            await asyncio.sleep(0)
            context.warn(api.Notice.ACCOUNT_EXPIRED)
            context.warn(RuntimeError("fixture-private"))
            for invalid in (("part", True), ("part", 0), ("part", 101), ("retry", -1), ("retry", False), ("fallback", 1), ("fixture-private", 1)):
                context.feedback(*invalid)
            await asyncio.sleep(0)
            assert not waiting.done() and current == d.get_batch(bid)

            for number in (3, 1, 3, 2):
                context.feedback("part", number)
            for remaining in (1, 1, 0):
                context.feedback("retry", remaining)
            context.feedback("fallback", 0)
            context.warn(api.Notice.QUOTA_REJECTED)
            notices = (api.Notice.ACCOUNT_EXPIRED, api.Notice.QUOTA_REJECTED)
            merged = await waiting
            (snapshot,) = merged.tasks
            assert snapshot == d.get_task(task.task_id)
            assert snapshot.completed_parts == (3, 1, 2) and snapshot.fell_back
            assert (snapshot.retry_count, snapshot.retries_left, snapshot.notices) == (3, 0, notices)
            assert (snapshot.phase, snapshot.completed_bytes, snapshot.total_bytes) == ("downloading", 10, 40)
            assert "fixture-private" not in repr(merged)

            # 读者暂停期间只保留一个计数和最后的剩余次数，重复的分片与警告不增长。
            for _ in range(500):
                context.feedback("part", 2)
                context.feedback("fallback", 0)
                context.feedback("retry", 2)
                context.warn(api.Notice.QUOTA_REJECTED)
            last = await fast.__anext__()
            (latest,) = last.tasks
            assert latest.retry_count == 503 and latest.retries_left == 2
            assert latest.completed_parts == (3, 1, 2) and latest.notices == notices
            assert snapshot.retry_count == 3
            release.set()
            result = await d.wait(bid)
            final = d.get_batch(bid)
            assert final.tasks[0].notices == result.volumes[0].warnings == result.warnings == notices
            assert final.tasks[0].completed_parts == latest.completed_parts and final.tasks[0].retry_count == 503
            context.feedback("part", 4)
            context.feedback("retry", 0)
            context.warn(api.Notice.SAVE_FAILED)
            assert d.get_batch(bid) == final
            assert [s async for s in slow] == [s async for s in fast] == [final]

    asyncio.run(asyncio.wait_for(check(), 10))


def test_started_wait_and_watch_survive_eviction_and_close(scenario):
    async def check():
        busy = asyncio.Event()

        async def run(task, context):
            busy.set()
            await asyncio.Future()

        before = asyncio.all_tasks()
        async with scenario(run, history_limit=1) as scope:
            d = scope.first
            active = await d.submit(await scope.plan("a"))
            await busy.wait()
            first = await d.submit(await scope.plan("b"))
            second = await d.submit(await scope.plan("c"))
            reader = d.watch(first.batch_id)
            late = d.watch(first.batch_id)
            assert await reader.__anext__() == first.snapshot
            waiter = asyncio.create_task(d.wait(first.batch_id))
            await asyncio.sleep(0)
            complete = await d.cancel_batch(first.batch_id)
            assert complete.result and await d.cancel_batch(first.batch_id) == complete
            await d.cancel_batch(second.batch_id)
            assert not waiter.done()
            await unavailable(d, first)
            with pytest.raises(api.RecordUnavailableError):
                await late.__anext__()
            assert await waiter == complete.result
            assert d.get_batch(active.batch_id).state is api.BatchState.RUNNING
            active_reader = d.watch(active.batch_id)
            await active_reader.__anext__()
        await scope.engine.__aexit__(None, None, None)
        assert asyncio.all_tasks() == before
        assert [s async for s in reader] == [complete]
        assert [s.state async for s in active_reader] == [api.BatchState.CANCELLED]

    asyncio.run(asyncio.wait_for(check(), 10))


def test_short_jobs_release_execution_objects_and_bound_history(scenario):
    async def check():
        refs = []

        async def run(task, context):
            refs.extend([weakref.ref(task), weakref.ref(context)])

        async with scenario(run, num_workers=4) as scope:
            d = scope.first
            manager = scope.engine._context.downloads()
            assert manager._pool is None
            bulk = await d.submit(await scope.plan([str(i) for i in range(1024)]))
            assert (await d.wait(bulk.batch_id)).summary.completed == 1024
            plan = await scope.plan(("single",))
            for _ in range(130):
                one = await d.submit(plan)
                assert (await d.wait(one.batch_id)).summary.completed == 1
            await unavailable(d, bulk)
            await asyncio.sleep(0)
            gc.collect()
            assert all(ref() is None for ref in refs)
            assert len(manager._records) == len(manager._history) == 128
            assert not manager._targets and not manager._pool.waiting and len(manager._workers) == 4
        assert not manager._workers and not manager._records and manager._pool is None

    asyncio.run(asyncio.wait_for(check(), 60))
