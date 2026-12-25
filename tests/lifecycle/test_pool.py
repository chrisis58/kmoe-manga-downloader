"""只验证池装配、依赖身份与作用域；账号业务及调度规则不在这里实现。"""

import asyncio
from pathlib import Path

import pytest

from kmdr import engine as api
from kmdr.engine._accounts.pool import CredentialPool
from kmdr.engine._accounts.store import AccountStore
from kmdr.engine._config.store import ConfigStore

pytestmark = pytest.mark.usefixtures("isolated_target")


def test_public_components_do_not_open_pool_before_list(isolated_target, monkeypatch):
    init = CredentialPool.__init__
    created = []

    def observe(pool, accounts):
        init(pool, accounts)
        created.append(pool)

    monkeypatch.setattr(CredentialPool, "__init__", observe)

    async def exercise():
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            configurer = engine.get(api.DefaultConfigurer)
            assert not isolated_target.exists()
            assert isinstance(await configurer.read(), api.ConfigView)
            assert not created
        assert not created
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            request = api.AccountListRequest()
            views = await asyncio.gather(manager.list(request), manager.list(request))
            assert all(isinstance(view, api.AccountListResult) and not view.accounts for view in views)
            assert created == [await engine._context.pool()]
        with pytest.raises(api.BusinessError):
            await manager.list(request)

    asyncio.run(exercise())


def test_pool_created_on_demand_and_closed_before_its_dependencies(isolated_target, monkeypatch):
    sample = Path(__file__).parents[1] / "baseline" / "fixtures" / "config" / "pool.utf-8.bin"
    isolated_target.write_bytes(sample.read_bytes())
    init = CredentialPool.__init__
    built, closed = [], []

    def observe(pool, accounts):
        built.append(accounts)
        init(pool, accounts)

    def track_close(resource):
        close = resource.aclose

        async def record(instance):
            await close(instance)
            closed.append(instance)

        monkeypatch.setattr(resource, "aclose", record)

    monkeypatch.setattr(CredentialPool, "__init__", observe)
    for kind in (ConfigStore, AccountStore, CredentialPool):
        track_close(kind)

    async def exercise():
        async with api.KmdrEngine() as engine:
            context = engine._context
            config = await context.config()
            accounts = await context.accounts()
            assert not built and not closed
            pool, *others = await asyncio.gather(*(context.pool() for _ in range(8)))
            assert isinstance(pool, CredentialPool) and all(other is pool for other in others)
            assert built == [accounts]
            (ref,) = pool.members()
            assert accounts.snapshot(ref) is accounts.snapshot(accounts.current())
        assert closed == [pool, accounts, config]
        with pytest.raises(api.BusinessError):
            pool.members()
        with pytest.raises(api.BusinessError):
            await context.pool()
        async with api.KmdrEngine() as restarted:
            other = await restarted._context.pool()
            assert other is not pool and len(built) == 2 and built[1] is not accounts
            with pytest.raises(api.BusinessError):
                built[1].snapshot(ref)

    asyncio.run(exercise())


def test_pool_constructor_failure_is_retryable_without_reopening_accounts(monkeypatch):
    init = CredentialPool.__init__
    attempts = []

    def intermittent(pool, accounts):
        attempts.append(accounts)
        if len(attempts) == 1:
            raise api.BusinessError(11)
        init(pool, accounts)

    monkeypatch.setattr(CredentialPool, "__init__", intermittent)

    async def exercise():
        async with api.KmdrEngine() as engine:
            context = engine._context
            failures = await asyncio.gather(context.pool(), context.pool(), return_exceptions=True)
            assert all(isinstance(e, api.BusinessError) and e.code == 11 for e in failures)
            assert len(attempts) == 1
            recovered = await context.pool()
            assert recovered is await context.pool() and recovered.members() == ()
            assert len(attempts) == 2 and attempts[0] is attempts[1] is await context.accounts()

    asyncio.run(exercise())


def test_cancelling_one_waiter_does_not_abort_shared_pool_initialization(monkeypatch):
    opening = ConfigStore.open

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()

        async def pause(target):
            entered.set()
            await release.wait()
            return await opening(target)

        monkeypatch.setattr(ConfigStore, "open", pause)
        async with api.KmdrEngine() as engine:
            context = engine._context
            first = asyncio.create_task(context.pool())
            second = asyncio.create_task(context.pool())
            try:
                await entered.wait()
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
                assert not second.done()
            finally:
                release.set()
            assert await second is await context.pool()

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
