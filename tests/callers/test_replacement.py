"""9.2：原样调用公开示例，切换六个实现和带可选字段的结果。"""

import asyncio
from dataclasses import dataclass, replace
from typing import Optional

import pytest

from examples import offline_components as original
from examples.engine_contracts import run
from kmdr import engine as api
from tests.callers.scope import public_scope
from tests.contracts.test_views import check_public


@dataclass(frozen=True)
class NewPage(api.CatalogPage):
    continuation: Optional[str] = None


@dataclass(frozen=True)
class NewList(api.AccountListResult):
    refreshed: Optional[int] = None


class Accounts(original.Accounts):
    async def list(self, request, *, include_statistics=False):
        previous = await super().list(request)
        return NewList(previous.accounts, previous.total_available_mb, previous.warnings, refreshed=0)


class Config(original.Config):
    async def read(self, *, include_defaults=False):
        return api.ConfigView("https://new.invalid", format="epub", retry=0)


class Login(original.Login):
    async def authenticate(self, request, *, allow_cached=True):
        assert request.for_download and request.auto_save
        return replace(await super().authenticate(request), verification=api.Verification.CACHED)


class Catalog(original.Catalog):
    async def catalog(self, request, auth, *, page_size=None):
        assert (await auth()).verification is api.Verification.CACHED
        previous = await super().catalog(request, auth)
        return NewPage(previous.books, previous.page, previous.total_pages, continuation="下一页")


class Details(original.Details):
    async def list(self, request, auth, *, include_tags=False):
        assert request.book.url == request.url
        return await super().list(request, auth)


class Downloads(original.Downloads):
    async def plan(self, account, details, selection, options, *, priority=None):
        assert options.format == "epub" and options.retry is None
        return await super().plan(account, details, selection, options)


@pytest.mark.parametrize("extended", [False, True], ids=["原契约", "替换实现及新增可选字段"])
@pytest.mark.parametrize("scenario", ["warning", "empty", "error", "failed_batch", "cancelled_batch", "cancelled_call"])
def test_same_caller_distinguishes_outcomes(extended, scenario, caplog, capsys):
    async def exercise():
        entered = asyncio.Event()
        catalog = Catalog if extended else original.Catalog
        downloads = Downloads if extended else original.Downloads

        class Search(catalog):
            async def catalog(self, request, auth):
                page = await super().catalog(request, auth)
                if scenario == "empty":
                    return replace(page, books=())
                if scenario == "error":
                    raise api.BusinessError(53, diagnostic="secret-header")
                if scenario == "cancelled_call":
                    entered.set()
                    await asyncio.Future()
                return page

        class Transfer(downloads):
            async def plan(self, *args, **kwargs):
                plan = await super().plan(*args, **kwargs)
                if scenario in ("failed_batch", "cancelled_batch"):
                    view = plan.view
                    return api.DownloadPlan(replace(view, pending=view.selected, skipped=(), estimate_mb=view.check.required_mb))
                return plan

            async def submit(self, plan):
                if not plan.view.pending:
                    return await super().submit(plan)
                (volume,) = plan.view.pending
                failed = scenario == "failed_batch"
                state = api.BatchState.FAILED if failed else api.BatchState.CANCELLED
                item_state = api.VolumeState.FAILED if failed else api.VolumeState.CANCELLED
                failure = api.BusinessError(51).info if failed else None
                item = api.VolumeResult(volume, item_state, "t", failure)
                summary = api.BatchSummary(selected=1, failed=int(failed), cancelled=int(not failed))
                result = api.BatchResult("b", state, (item,), summary, failure)
                task = api.VolumeTaskSnapshot("t", "b", volume, item_state, "收尾", result=item)
                self._batches["b"] = api.BatchSnapshot("b", state, summary, tasks=(task,), result=result)
                return api.SubmissionResult(self._batches["b"])

            def get_task(self, task_id):
                assert task_id == "t"
                return self.get_batch("b").tasks[0]

        classes = dict(
            accounts=Accounts if extended else original.Accounts,
            config=Config if extended else original.Config,
            login=Login if extended else original.Login,
            search=Search,
            details=Details if extended else original.Details,
            download=Transfer,
        )
        components = {cls: cls(set(), {}) if cls is Transfer else cls() for cls in classes.values()}
        calls = []
        scope = public_scope(components, calls)
        operation = asyncio.create_task(run(scope, **classes))
        if scenario == "cancelled_call":
            await entered.wait()
            operation.cancel()
            with pytest.raises(asyncio.CancelledError):
                await operation
        elif scenario == "error":
            with pytest.raises(api.BusinessError) as error:
                await operation
            assert error.value.code == 53 and error.value.diagnostic is None
            check_public(error.value.info)
        elif scenario == "empty":
            assert await operation is None
        else:
            status, listing, batch = await operation
            check_public((status, listing, batch))
            assert status.warnings == (api.Notice.SAVE_FAILED,) and listing.total_available_mb == 20
            assert isinstance(listing, NewList) is extended
            if scenario == "failed_batch":
                assert batch.state is api.BatchState.FAILED and batch.first_failure.code == 51
                assert batch.summary.failed == 1 and batch.volumes[0].error == batch.first_failure
            elif scenario == "cancelled_batch":
                assert batch.state is api.BatchState.CANCELLED and batch.first_failure is None and batch.summary.cancelled == 1
            else:
                assert batch.state is api.BatchState.SUCCEEDED and batch.summary.skipped == 1
        expected = list(classes.values())
        assert calls == (expected[:4] if scenario in ("empty", "error", "cancelled_call") else expected)

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
    output = capsys.readouterr()
    assert not output.out and not output.err
    assert not any(value in caplog.text for value in ("secret-", "KmoeGateway", "ExecutionContext"))
