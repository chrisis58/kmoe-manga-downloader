"""从调用方角度固定公开契约，不依赖存储、会话、执行上下文或真实调度。"""

import asyncio
import inspect
from dataclasses import FrozenInstanceError, replace
from typing import get_type_hints

import pytest

from examples.engine_contracts import run
from examples.offline_components import Accounts, Catalog, Config, Details, Downloads, Login, OfflineEngine
from examples.shared_models import sample_details
from kmdr import engine as api


def test_public_surface_and_call_styles():
    assert set(api.__all__).isdisjoint({"EngineContext", "AccountStore", "Credential", "ExecutionContext", "VolumeTask", "DownloadTaskManager"})
    assert not hasattr(api, "ExecutionContext") and not hasattr(api, "VolumeTask")
    assert {name for name in vars(api.KmdrEngine) if not name.startswith("_")} == {"get"}
    assert not inspect.iscoroutinefunction(api.KmdrEngine.get)
    assert inspect.iscoroutinefunction(api.KmdrEngine.__aenter__) and inspect.iscoroutinefunction(api.KmdrEngine.__aexit__)
    options = inspect.signature(OfflineEngine).parameters
    assert all(options[key].default is None for key in ("num_workers", "queue_size", "history_limit"))
    methods = {
        api.Authenticator: ("authenticate",),
        api.Cataloger: ("catalog",),
        api.Lister: ("list",),
        api.AccountManager: ("status", "list", "refresh", "add", "remove", "update", "use"),
        api.Configurer: ("read", "set_options", "unset", "clear", "set_base_url"),
        api.Downloader: ("plan", "submit", "get_batch", "get_task", "watch", "wait", "cancel_batch"),
    }
    for cls, names in methods.items():
        assert inspect.isabstract(cls) and issubclass(cls, api.Component)
        for name in names:
            method = getattr(cls, name)
            assert inspect.iscoroutinefunction(method) == (name not in ("get_batch", "get_task", "watch"))
            assert "return" in get_type_hints(method)
    assert get_type_hints(api.AccountManager.status) == {"request": api.StatusRequest, "return": api.AccountView}
    assert get_type_hints(api.AccountManager.refresh)["return"] is api.AccountListResult
    inspect.signature(api.Downloader.plan).bind(None, None, None, None, None)
    interval = inspect.signature(api.Downloader.watch).parameters["min_interval"]
    assert interval.kind == inspect.Parameter.KEYWORD_ONLY and interval.default == 0.25


def test_required_inputs_and_omitted_values():
    for cls in (
        api.ListRequest,
        api.AddAccountRequest,
        api.AccountRequest,
        api.UpdateAccountRequest,
        api.SetOptionsRequest,
        api.UnsetRequest,
        api.ClearRequest,
        api.SetBaseUrlRequest,
    ):
        with pytest.raises(TypeError):
            cls()
    with pytest.raises(TypeError):
        api.AddAccountRequest("fixture")
    with pytest.raises(TypeError):
        inspect.signature(api.Downloader.plan).bind(None, None, None, None)
    assert api.CatalogRequest().page == 1 and api.AccountListRequest().num_workers == 3
    assert api.AuthRequest().auto_save and not api.AuthRequest().for_download
    assert api.AddAccountRequest("fixture", "dummy").order == 0
    assert api.DownloadOptions().retry is None and api.DownloadOptions(retry=0).retry == 0
    assert api.DownloadOptions().format is None and api.ConnectionOptions().proxy is None


def test_example_status_does_not_require_separate_login():
    calls = []

    class Status(Accounts):
        async def status(self, request):
            calls.append("status")
            return await super().status(request)

    class Auth(Login):
        async def authenticate(self, request):
            calls.append("download-auth")
            return await super().authenticate(request)

    engine = OfflineEngine(num_workers=2)
    status, members, result = asyncio.run(
        run(engine, accounts=Status, config=Config, login=Auth, search=Catalog, details=Details, download=Downloads)
    )
    assert calls == ["status", "download-auth"]
    assert status.warnings == (api.Notice.SAVE_FAILED,)
    assert members.quota_known and members.total_available_mb == 20
    assert result.state is api.BatchState.SUCCEEDED and result.summary.skipped == 1
    with pytest.raises(api.BusinessError):
        engine.get(Auth)


def test_management_requests_and_separate_conflicts():
    class Busy(Accounts):
        async def use(self, request):
            raise api.AccountBusyError()

    class Occupied(OfflineEngine):
        async def __aenter__(self):
            raise api.ConfigInUseError()

    async def exercise():
        with pytest.raises(api.ConfigInUseError) as occupied:
            async with Occupied():
                pytest.fail("独占失败的引擎不能进入作用域")
        async with OfflineEngine() as engine:
            manager = engine.get(Accounts)
            assert manager is engine.get(Accounts)
            refreshed = await manager.refresh(api.AccountListRequest())
            assert refreshed.accounts[0].warnings == (api.Notice.REFRESH_FAILED,)
            assert refreshed.accounts[1].available_mb == 20 and not refreshed.quota_known
            assert refreshed.warnings == (api.Notice.SAVE_FAILED,)
            with pytest.raises(FrozenInstanceError):
                refreshed.accounts[0].note = "不可写"
            target = api.AccountRequest("fixture")
            with pytest.raises(api.AccountBusyError) as busy:
                await engine.get(Busy).use(target)
            assert (occupied.value.code, busy.value.code) == (14, 24)
            config = engine.get(Config)
            operations = (
                await manager.add(api.AddAccountRequest("fixture", "dummy")),
                await manager.update(api.UpdateAccountRequest("fixture", note="备注")),
                await manager.use(target),
                await manager.remove(target),
                await config.set_options(api.SetOptionsRequest((("retry", 0),))),
                await config.unset(api.UnsetRequest("retry")),
                await config.clear(api.ClearRequest("option")),
                await config.set_base_url(api.SetBaseUrlRequest("https://mock.invalid")),
            )
            assert all(isinstance(op, api.OperationResult) and op.changed for op in operations)

    asyncio.run(exercise())


def test_submission_empty_skipped_and_rejected():
    class Alternate(Downloads):
        async def plan(self, account, details, selection, options, *, extra=None):
            return await super().plan(account, details, selection, options)

    async def exercise():
        async with OfflineEngine() as engine:
            downloader = engine.get(Downloads)
            alternate = engine.get(Alternate)
            login = await engine.get(Login).authenticate(api.AuthRequest())
            source = sample_details()
            details = api.BookDetails(source.book, source.volumes[:1])
            options = api.DownloadOptions()
            empty = await downloader.plan(login.account, details, api.VolumeSelection(ids=frozenset()), options)
            receipt = await downloader.submit(empty)
            assert receipt.batch_id is None and receipt.summary == api.BatchSummary() and not receipt.skipped
            plan = await alternate.plan(login.account, details, api.VolumeSelection(), options)
            assert plan.view.book is details.book and plan.view.selected[0] is details.volumes[0]
            for invalid in (plan.view, api.DownloadPlan(plan.view)):
                with pytest.raises(api.InvalidPlanError):
                    await downloader.submit(invalid)
            with pytest.raises(api.BusinessError) as missing:
                await downloader.plan(login.account, details, api.VolumeSelection(ids={"bad"}), options)
            assert missing.value.code == 41
            accepted = await downloader.submit(plan)
            assert accepted.batch_id and accepted.snapshot.state is api.BatchState.SUCCEEDED
            assert accepted.summary == api.BatchSummary(selected=1, skipped=1)
            assert accepted.skipped[0].skip_reason is api.SkipReason.EXISTS
            batch_id = accepted.batch_id
            assert [s async for s in alternate.watch(batch_id)] == [accepted.snapshot]
            assert await downloader.cancel_batch(batch_id) == alternate.get_batch(batch_id)
            assert await downloader.wait(batch_id) == accepted.snapshot.result
            for value in (-1, float("nan"), float("inf")):
                iterator = downloader.watch(batch_id, min_interval=value)
                with pytest.raises(api.BusinessError) as invalid_interval:
                    await iterator.__anext__()
                assert (invalid_interval.value.code, invalid_interval.value.diagnostic) == (41, "min_interval")
            with pytest.raises(api.RecordUnavailableError):
                await downloader.watch("unknown").__anext__()
        async with OfflineEngine() as other:
            with pytest.raises(api.InvalidPlanError):
                await other.get(Downloads).submit(plan)

    asyncio.run(exercise())


def test_unsubmitted_fixture_has_no_record():
    async def exercise():
        async with OfflineEngine() as engine:
            downloads = engine.get(Downloads)
            auth = await engine.get(Login).authenticate(api.AuthRequest())
            plan = await downloads.plan(auth.account, sample_details(), api.VolumeSelection(), api.DownloadOptions())
            assert plan.view.selected
            with pytest.raises(api.RecordUnavailableError):
                downloads.get_batch("batch")
            with pytest.raises(api.RecordUnavailableError):
                await downloads.wait("batch")
            with pytest.raises(api.RecordUnavailableError):
                await downloads.watch("batch").__anext__()
            with pytest.raises(api.RecordUnavailableError):
                await downloads.cancel_batch("batch")

    asyncio.run(exercise())


def test_two_receipts_preserve_nonfirst_volumes_across_implementations():
    class Alternate(Downloads):
        pass

    async def exercise():
        async with OfflineEngine() as engine:
            one, two = engine.get(Downloads), engine.get(Alternate)
            auth = await engine.get(Login).authenticate(api.AuthRequest())
            details = sample_details()
            _, second, third = details.volumes
            left = await one.plan(auth.account, details, api.VolumeSelection(ids={second.id}), api.DownloadOptions())
            right = await two.plan(auth.account, details, api.VolumeSelection(ids={third.id, second.id}), api.DownloadOptions())
            a, b = await two.submit(left), await one.submit(right)
            assert a.skipped[0].volume is second
            assert a.batch_id and b.batch_id and a.batch_id != b.batch_id
            for receipt, expected in ((a, (second,)), (b, (second, third))):
                assert receipt.summary == api.BatchSummary(selected=len(expected), skipped=len(expected))
                assert len(receipt.skipped) == len(expected)
                assert all(item.volume is expected[i] for i, item in enumerate(receipt.skipped))
                for reader in (one, two):
                    assert reader.get_batch(receipt.batch_id) == receipt.snapshot
                    assert [s async for s in reader.watch(receipt.batch_id)] == [receipt.snapshot]
                    result = await reader.wait(receipt.batch_id)
                    assert result.volumes == receipt.skipped
                    assert all(item.volume is expected[i] for i, item in enumerate(result.volumes))
                    assert await reader.cancel_batch(receipt.batch_id) == receipt.snapshot
        async with OfflineEngine() as other:
            with pytest.raises(api.RecordUnavailableError):
                other.get(Downloads).get_batch(a.batch_id)

    asyncio.run(exercise())


@pytest.mark.parametrize("cancel", [False, True])
def test_wait_observation_and_batch_cancellation_are_distinct(cancel):
    async def exercise():
        volume = sample_details().volumes[0]
        task = api.VolumeTaskSnapshot("task", "batch", volume, api.VolumeState.RUNNING, "传输", completed_bytes=8)
        current = api.BatchSnapshot("batch", api.BatchState.RUNNING, api.BatchSummary(selected=1), tasks=(task,))
        waiting, done = asyncio.Event(), asyncio.Event()
        cancellations = []

        class Live(Downloads):
            def get_task(self, task_id):
                assert task_id == task.task_id
                return current.tasks[0]

            def get_batch(self, batch_id):
                assert batch_id == current.batch_id
                return current

            async def watch(self, batch_id, *, min_interval=0.25):
                initial = self.get_batch(batch_id)
                yield initial
                if initial.result is None:
                    await done.wait()
                    yield self.get_batch(batch_id)

            async def wait(self, batch_id):
                waiting.set()
                await done.wait()
                return self.get_batch(batch_id).result

            async def cancel_batch(self, batch_id):
                nonlocal current
                cancellations.append(batch_id)
                current = replace(current, state=api.BatchState.STOPPING)
                return current

        class OtherStrategy(Live):
            pass

        async with OfflineEngine() as engine:
            downloader = engine.get(Live)
            other = engine.get(OtherStrategy)
            assert other is not downloader and other.get_task("task") is downloader.get_task("task") is task
            observer = downloader.watch("batch", min_interval=0)
            assert await observer.__anext__() == downloader.get_batch("batch")
            await observer.aclose()
            leave = asyncio.create_task(downloader.wait("batch"))
            await waiting.wait()
            leave.cancel()
            with pytest.raises(asyncio.CancelledError):
                await leave
            assert not cancellations and not done.is_set()
            remaining = other.watch("batch")
            first = await remaining.__anext__()
            if cancel:
                assert (await downloader.cancel_batch("batch")).state is api.BatchState.STOPPING
                assert cancellations == ["batch"]
            error = None if cancel else api.BusinessError(51).info
            state = api.BatchState.CANCELLED if cancel else api.BatchState.FAILED
            volume_state = api.VolumeState.CANCELLED if cancel else api.VolumeState.FAILED
            summary = api.BatchSummary(selected=1, cancelled=int(cancel), failed=int(not cancel))
            terminal = api.VolumeResult(volume, volume_state, "task", error=error)
            result = api.BatchResult("batch", state, (terminal,), summary, first_failure=error)
            final_task = replace(task, state=volume_state, result=terminal)
            current = api.BatchSnapshot("batch", state, summary, tasks=(final_task,), result=result)
            done.set()
            assert first.state is api.BatchState.RUNNING and first.tasks[0].result is None
            assert [s async for s in remaining] == [downloader.get_batch("batch")]
            assert [s async for s in downloader.watch("batch")] == [current]
            assert await other.wait("batch") is result and result.first_failure is error
            assert downloader.get_task("task").result is terminal

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
