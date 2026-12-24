import asyncio
import inspect

import pytest

from examples.shared_models import sample_details
from kmdr import engine as api


class Online(api.Authenticator):
    mode = api.Verification.ONLINE

    async def authenticate(self, request):
        if request.username == "invalid":
            raise api.BusinessError(21)
        view = api.AccountView(request.username, "active", 0)
        return api.AuthResult(api.AccountRef(), self.mode, view)


class Cached(Online):
    mode = api.Verification.CACHED


class Search(api.Cataloger):
    async def catalog(self, request, auth):
        await auth()
        if request.keyword == "损坏":
            raise api.BusinessError(53)
        return api.CatalogPage((sample_details().book,) if request.page == 1 else (), request.page, 2)


class Followed(api.Cataloger):
    async def catalog(self, request, auth):
        await auth()
        return api.CatalogPage(())


class Details(api.Lister):
    async def list(self, request, auth):
        if request.url == "/blocked":
            await auth()
            raise api.BusinessError(44)
        details = sample_details()
        return api.BookDetails(request.book or details.book, details.volumes)


@pytest.mark.parametrize("implementation", [Online, Cached])
def test_replace_queries(implementation):
    assert all(inspect.isabstract(cls) for cls in (api.Authenticator, api.Cataloger, api.Lister))

    async def run():
        async with api.shared_auth(implementation(), api.AuthRequest("fixture")) as auth:
            result = await auth()
            assert result.verification is implementation.mode
            page = await Search().catalog(api.CatalogRequest("书"), auth)
            assert (page.page, page.total_pages, page.count) == (1, 2, 1)
            book = page.books[0]
            details = await Details().list(api.ListRequest(book.url, book), auth)
            assert details.book is book and [v.index for v in details.volumes] == [10, 20, 30]
            empty = await Search().catalog(api.CatalogRequest("书", 2), auth)
            assert (empty.page, empty.total_pages, empty.count) == (2, 2, 0)
            assert (await Followed().catalog(api.CatalogRequest(), auth)).books == ()
            with pytest.raises(api.BusinessError) as parse:
                await Search().catalog(api.CatalogRequest("损坏"), auth)
            assert parse.value.code == 53
            with pytest.raises(api.BusinessError) as blocked:
                await Details().list(api.ListRequest("/blocked"), auth)
            assert blocked.value.code == 44
        with pytest.raises(RuntimeError, match="已结束"):
            await auth()

    asyncio.run(run())


@pytest.mark.parametrize("failure", [False, True])
def test_shared_result_or_original_error_survives_waiter_cancellation(failure):
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        class Slow(Online):
            async def authenticate(self, request):
                calls.append(request)
                entered.set()
                await release.wait()
                return await super().authenticate(request)

        request = api.AuthRequest("invalid" if failure else "fixture")
        async with api.shared_auth(Slow(), request) as auth:
            first, second = asyncio.create_task(auth()), asyncio.create_task(auth())
            await entered.wait()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            release.set()
            a, b = await asyncio.gather(second, auth(), return_exceptions=True)
            assert calls == [request] and a is b
            if failure:
                assert isinstance(a, api.BusinessError) and a.code == 21
            else:
                assert a is await auth()

    asyncio.run(run())


def test_operation_cancellation_joins_authentication():
    async def run():
        started, stopped = asyncio.Event(), asyncio.Event()

        class Pending(api.Authenticator):
            async def authenticate(self, request):
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    stopped.set()

        async def operation():
            async with api.shared_auth(Pending(), api.AuthRequest()) as auth:
                await auth()

        owner = asyncio.create_task(operation())
        await started.wait()
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        assert stopped.is_set()
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(run())


@pytest.mark.parametrize("cancel_body", [False, True], ids=["normal-exit", "cancelled-owner"])
def test_owner_cancellation_does_not_interrupt_async_auth_cleanup(cancel_body):
    async def run():
        initial_tasks = asyncio.all_tasks()
        started, cleaning, release, finished = (asyncio.Event() for _ in range(4))
        interruptions = []

        class Pending(api.Authenticator):
            async def authenticate(self, request):
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    cleaning.set()
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        interruptions.append("收尾被再次取消")
                        raise
                    finished.set()

        async def operation():
            async with api.shared_auth(Pending(), api.AuthRequest()) as auth:
                if cancel_body:
                    await auth()
                else:
                    await started.wait()

        owner = asyncio.create_task(operation())
        await started.wait()
        if cancel_body:
            owner.cancel()
        await cleaning.wait()
        try:
            # 每次都让负责人有机会处理取消，不能只屏蔽第一次或提前返回。
            for _ in range(2):
                turn = asyncio.Event()
                owner.cancel()
                asyncio.get_running_loop().call_soon(turn.set)
                await turn.wait()
                assert not interruptions and not owner.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await owner
        assert finished.is_set() and asyncio.all_tasks() == initial_tasks

    asyncio.run(asyncio.wait_for(run(), timeout=5))


def test_degraded_authorization_is_operation_local():
    class Unstable(Online):
        async def authenticate(self, request):
            if request.for_download:
                view = api.AccountView(request.username, "active", None)
                return api.AuthResult(api.AccountRef(), api.Verification.DEGRADED, view, (api.Notice.DEGRADED,))
            return await super().authenticate(request)

    async def run():
        implementation = Unstable()
        async with api.shared_auth(implementation, api.AuthRequest("fixture", for_download=True)) as download:
            async with api.shared_auth(implementation, api.AuthRequest("fixture")) as normal:
                a, b = await asyncio.gather(download(), normal())
                assert a.account is not b.account
                assert a.verification is api.Verification.DEGRADED and not a.view.quota_known
                assert b.verification is api.Verification.ONLINE and b.view.available_mb == 0 and not b.warnings

    asyncio.run(run())
