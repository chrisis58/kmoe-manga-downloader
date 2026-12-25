"""受控准备窗口下的整批接收、拒绝和回滚。"""

import asyncio
import threading
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from kmdr import engine as api
from kmdr.engine._scheduling import tasks as _tasks


@contextmanager
def paused_scan(monkeypatch):
    """在线程完成第一次文件读取后暂停，只让后续提交通过。"""
    loop = asyncio.get_running_loop()
    reached = asyncio.Event()
    release = threading.Event()
    checks = []
    original = _tasks._inspect

    def inspect(targets):
        result = original(targets)
        checks.append(result)
        if len(checks) == 1:
            loop.call_soon_threadsafe(reached.set)
            assert release.wait(5)
        return result

    monkeypatch.setattr(_tasks, "_inspect", inspect)
    try:
        yield reached, checks
    finally:
        release.set()


def test_empty_existing_forged_and_foreign_plans_need_no_workers(scenario):
    async def check():
        async with scenario() as scope:
            d = scope.first
            for call in (d.get_batch, d.get_task):
                with pytest.raises(api.RecordUnavailableError):
                    call("missing")
            with pytest.raises(api.RecordUnavailableError):
                await d.watch("missing").__anext__()
            manager = scope.engine._context.downloads()
            empty = await d.submit(await scope.plan(""))
            assert empty.batch_id is None and empty.summary == api.BatchSummary()
            plan = await scope.plan("a")
            for invalid in (plan.view, replace(plan), replace(plan, view=replace(plan.view, strategy="other"))):
                with pytest.raises(api.InvalidPlanError):
                    await d.submit(invalid)
            changed = await scope.plan("b")
            object.__setattr__(changed.view.selected[0], "name", "changed")
            with pytest.raises(api.InvalidPlanError):
                await d.submit(changed)
            assert not manager._records
            scope.target("a").parent.mkdir()
            scope.target("a").touch()
            receipt = await scope.second.submit(plan)
            assert receipt.batch_id and receipt.snapshot.state is api.BatchState.SUCCEEDED
            assert receipt.snapshot == d.get_batch(receipt.batch_id)
            assert receipt.skipped[0].skip_reason is api.SkipReason.EXISTS
            assert receipt.summary == api.BatchSummary(selected=1, skipped=1)
            assert (await d.wait(receipt.batch_id)) == receipt.snapshot.result
            assert not scope.calls and manager._pool is None and not manager._workers
        async with scenario() as other:
            with pytest.raises(api.InvalidPlanError):
                await other.first.submit(plan)

    asyncio.run(check())


@pytest.mark.parametrize("race", ["duplicate", "conflict", "capacity", "close"])
def test_revalidate_after_scan(scenario, monkeypatch, race):
    async def check():
        started = asyncio.Event()

        async def run(task, context):
            started.set()
            await asyncio.Future()

        async with scenario(run, queue_size=1) as scope:
            d = scope.first
            manager = scope.engine._context.downloads()
            deferred = await scope.plan("a", retry=4)
            with paused_scan(monkeypatch) as (reached, _):
                pending = asyncio.create_task(d.submit(deferred))
                await reached.wait()
                if race == "close":
                    closing = asyncio.create_task(scope.engine.__aexit__(None, None, None))
                    await asyncio.sleep(0)
                    assert not closing.done()
                else:
                    original = await d.submit(await scope.plan("a" if race == "duplicate" else "b", names="a" if race == "conflict" else None))
                    await started.wait()
                    if race == "capacity":
                        await d.submit(await scope.plan("c"))
            if race == "close":
                with pytest.raises(api.BusinessError) as error:
                    await pending
                assert error.value.code == 11
                await closing
                assert not manager._records and not manager._targets and manager._pool is None
            elif race == "duplicate":
                duplicate = await pending
                (skip,) = duplicate.skipped
                assert skip.skip_reason is api.SkipReason.DUPLICATE and skip.original_batch_id == original.batch_id
                assert skip.original_task_id == original.snapshot.tasks[0].task_id
                assert (await d.cancel_batch(duplicate.batch_id)) == duplicate.snapshot
                assert d.get_batch(original.batch_id).state is api.BatchState.RUNNING
            elif race == "conflict":
                with pytest.raises(api.PathConflictError):
                    await pending
                assert len(manager._records) == len(manager._targets) == 1
            else:
                with pytest.raises(api.CapacityError) as error:
                    await pending
                assert (error.value.kind, error.value.required, error.value.available) == (api.CapacityReason.TEMPORARILY_FULL, 1, 0)
                assert len(manager._records) == len(manager._targets) == 2
            assert not manager._preparing

    asyncio.run(asyncio.wait_for(check(), 10))


@pytest.mark.parametrize("action", ["tamper", "cancel"])
def test_scan_never_accepts_a_tampered_or_cancelled_submission(scenario, monkeypatch, action):
    async def check():
        async with scenario() as scope:
            manager = scope.engine._context.downloads()
            plan = await scope.plan("a")
            with paused_scan(monkeypatch) as (reached, _):
                pending = asyncio.create_task(scope.first.submit(plan))
                await reached.wait()
                if action == "tamper":
                    object.__setattr__(plan.view.selected[0], "id", "changed")
                else:
                    pending.cancel()
            with pytest.raises(api.InvalidPlanError if action == "tamper" else asyncio.CancelledError):
                await pending
            assert not manager._preparing and not manager._records and not manager._targets
            assert manager._pool is None and not scope.calls

    asyncio.run(asyncio.wait_for(check(), 10))


@pytest.mark.parametrize("mutation", ["id", "size", "book", "receipt", "cancel"])
def test_queued_model_tampering_cannot_change_execution_or_kill_worker(scenario, mutation):
    async def check():
        started, release = asyncio.Event(), asyncio.Event()
        executed = []

        async def run(task, context):
            executed.append(task)
            if task.volume.id == "a":
                started.set()
                await release.wait()

        async with scenario(run) as scope:
            d = scope.first
            first = await d.submit(await scope.plan("a"))
            await started.wait()
            plan = await scope.plan("b")
            second = await d.submit(plan)
            (item,) = second.snapshot.tasks
            key = item.task_id
            if mutation == "receipt":
                object.__setattr__(item, "task_id", "forged")
                object.__setattr__(d.get_task(key), "state", api.VolumeState.FAILED)
                assert d.get_task(key).state is api.VolumeState.QUEUED
            elif mutation == "book":
                object.__setattr__(plan.view.book, "id", "other")
            elif mutation == "id":
                object.__setattr__(plan.view.selected[0], "id", "other")
            else:
                object.__setattr__(item.volume, "size", "invalid")
                if mutation == "cancel":
                    await d.cancel_batch(second.batch_id)
            release.set()
            assert (await d.wait(first.batch_id)).summary.completed == 1
            result = await d.wait(second.batch_id)
            assert d.get_task(key).result == result.volumes[0]
            assert (result.volumes[0].volume.id, result.volumes[0].volume.size) == ("b", 32.0)
            if mutation == "receipt":
                assert result.summary.completed == 1
                assert executed[-1].volume is plan.view.selected[0] and executed[-1].book is plan.view.book
            else:
                assert len(executed) == 1
                if mutation == "cancel":
                    assert result.summary.cancelled == 1
                else:
                    assert result.summary.failed == 1 and result.first_failure.code == 46
            retry = await d.submit(await scope.plan("b"))
            assert (await d.wait(retry.batch_id)).summary.completed == 1

    asyncio.run(asyncio.wait_for(check(), 10))


def test_published_during_scan_is_skipped_even_when_queue_is_full(scenario, monkeypatch):
    async def check():
        started = asyncio.Event()

        async def run(task, context):
            if task.volume.id == "a":
                path = Path(task.target_path)
                path.parent.mkdir()
                path.write_bytes(b"new")
            else:
                started.set()
                await asyncio.Future()

        async with scenario(run, queue_size=1, history_limit=1) as scope:
            d = scope.first
            plan = await scope.plan("a")
            with paused_scan(monkeypatch) as (reached, checks):
                pending = asyncio.create_task(d.submit(plan))
                await reached.wait()
                assert not checks[0][0][1]
                first = await d.submit(plan)
                assert (await d.wait(first.batch_id)).summary.completed == 1
                await d.submit(await scope.plan("b"))
                await started.wait()
                await d.submit(await scope.plan("c"))
            receipt = await pending
            assert checks[-1][0][1] and receipt.skipped[0].skip_reason is api.SkipReason.EXISTS
            assert receipt.snapshot.state is api.BatchState.SUCCEEDED
            assert len(scope.calls) == 2 and not scope.engine._context.downloads()._preparing

    asyncio.run(asyncio.wait_for(check(), 10))


def test_capacity_batch_duplicates_and_late_files(scenario):
    async def check():
        started, release = asyncio.Event(), asyncio.Event()

        async def run(task, context):
            started.set()
            await release.wait()

        async with scenario(run, queue_size=2) as scope:
            d = scope.first
            manager = scope.engine._context.downloads()
            with pytest.raises(api.CapacityError) as error:
                await d.submit(await scope.plan("abc"))
            assert (error.value.kind, error.value.required, error.value.available) == (api.CapacityReason.BATCH_TOO_LARGE, 3, 2)
            with pytest.raises(api.PathConflictError):
                await d.submit(await scope.plan("ab", names="aa"))
            assert not manager._records and not manager._targets and manager._pool is None
            first = await d.submit(await scope.plan("aa"))
            assert first.skipped[0].original_batch_id == first.batch_id
            assert first.skipped[0].original_task_id == first.snapshot.tasks[0].task_id
            await started.wait()
            late = await d.submit(await scope.plan("b"))
            with pytest.raises(api.CapacityError) as error:
                await d.submit(await scope.plan("abcd"))
            assert (error.value.kind, error.value.required, error.value.available) == (api.CapacityReason.TEMPORARILY_FULL, 2, 1)
            assert len(manager._records) == len(manager._targets) == 2 and len(manager._pool.waiting) == 1
            scope.target("b").parent.mkdir()
            scope.target("b").touch()
            release.set()
            assert (await d.wait(first.batch_id)).summary == api.BatchSummary(2, 1, 1)
            assert (await d.wait(late.batch_id)).volumes[0].skip_reason is api.SkipReason.EXISTS
            assert scope.calls == [("first", "a", 0)]

    asyncio.run(asyncio.wait_for(check(), 10))


@pytest.mark.parametrize("fault", ["startup", "enqueue"])
def test_roll_back_partial_start_and_enqueue(scenario, monkeypatch, fault):
    async def check():
        async with scenario(num_workers=2, queue_size=2) as scope:
            d = scope.first
            manager = scope.engine._context.downloads()
            plan = await scope.plan("ab")
            calls = []
            spawn = _tasks._spawn

            def fail_second(coro):
                if coro.cr_code is manager._consume.__func__.__code__:
                    calls.append(True)
                    if len(calls) == 2:
                        coro.close()
                        raise RuntimeError("fixture-private")
                return spawn(coro)

            class BrokenQueue(OrderedDict):
                def __setitem__(self, key, value):
                    super().__setitem__(key, value)
                    if len(self) == 2:
                        raise RuntimeError("fixture-private")

            with monkeypatch.context() as patch:
                if fault == "startup":
                    patch.setattr(_tasks, "_spawn", fail_second)
                else:
                    patch.setattr(_tasks, "OrderedDict", BrokenQueue)
                with pytest.raises(api.BusinessError) as error:
                    await d.submit(plan)
                assert error.value.code == 11 and error.value.__context__ is None
            assert not manager._records and not manager._targets and manager._pool is None
            receipt = await d.submit(plan)
            assert (await d.wait(receipt.batch_id)).summary == api.BatchSummary(2, 2)
            assert len(manager._workers) == 2 and len(scope.calls) == 2

    asyncio.run(asyncio.wait_for(check(), 10))
