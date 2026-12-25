"""只在账号边界控制刷新收尾时序；真实刷新合并和凭证验证由账号专项覆盖。"""

import asyncio

import pytest
from aiohttp import ClientSession

from kmdr import engine as api
from kmdr.engine._accounts import pool as _pool
from kmdr.engine._accounts import store as _accounts
from kmdr.engine._config import store as _config
from kmdr.engine._site import gateway as _gateway

pytestmark = pytest.mark.usefixtures("isolated_target")
SITE = "https://fixture.invalid"
OPTIONS = api.ConnectionOptions()


def _observe_shutdown(monkeypatch, events, drain):
    class Accounts:
        def __init__(self, config):
            self.config = config

        def stop(self):
            events.append("stop")

        async def close_refreshes(self):
            events.append("drain")
            await drain()

        async def aclose(self):
            events.append("accounts")

    def watch(kind, name, method="aclose"):
        original = getattr(kind, method)

        async def close(obj):
            events.append(name)
            await original(obj)

        monkeypatch.setattr(kind, method, close)

    monkeypatch.setattr(_accounts, "AccountStore", Accounts)
    watch(_gateway.KmoeGateway, "gateway")
    watch(ClientSession, "session", "close")
    watch(_pool.CredentialPool, "pool")
    watch(_config.ConfigStore, "config")


def test_shutdown_without_accounts_never_requests_a_store(monkeypatch, isolated_target):
    def unexpected(*args):
        pytest.fail("关闭不能触发账号懒加载")

    monkeypatch.setattr(_accounts, "AccountStore", unexpected)

    async def exercise():
        async with api.KmdrEngine() as scope:
            monkeypatch.setattr(scope._context, "accounts", unexpected)
        assert not isolated_target.exists()
        async with api.KmdrEngine() as scope:
            monkeypatch.setattr(scope._context, "accounts", unexpected)
            session = await scope._context.session(SITE, OPTIONS)
            await scope._context.config()
        assert session.closed

    asyncio.run(exercise())


def test_late_account_store_is_reclaimed_without_becoming_ready(monkeypatch):
    async def exercise():
        started = asyncio.Event()
        events = []

        async def unexpected():
            pytest.fail("不能向未发布的账号存储请求刷新收尾")

        _observe_shutdown(monkeypatch, events, unexpected)
        scope = await api.KmdrEngine().__aenter__()
        context = scope._context
        config = await context.config()

        async def late():
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                # 初始化已取得资源但来不及交付。作用域只接管关闭，不再发布。
                return _accounts.AccountStore(config)

        opening = asyncio.create_task(context._resource("accounts", late))
        await started.wait()
        await scope.__aexit__(None, None, None)
        with pytest.raises(api.BusinessError) as failed:
            await opening
        assert failed.value.code == 11 and events == ["accounts", "config"]
        assert not context._ready and not context._pending

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


@pytest.mark.parametrize("connection_first", [False, True], ids=["pool-first", "connection-first"])
@pytest.mark.parametrize("failure", [False, True], ids=["normal", "drain-error"])
def test_refreshes_drain_before_reverse_cleanup_and_unlock(monkeypatch, connection_first, failure):
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        events = []

        async def drain():
            entered.set()
            await release.wait()
            events.append("drained")
            if failure:
                raise api.BusinessError(51)

        _observe_shutdown(monkeypatch, events, drain)
        scope = await api.KmdrEngine().__aenter__()
        context = scope._context
        exits = []
        try:
            if connection_first:
                await context.gateway(SITE, OPTIONS)
            await context.pool()
            session = await context.session(SITE, OPTIONS)
            context.stop()
            assert events == ["stop"]
            with pytest.raises(api.BusinessError):
                await context.accounts()
            exits = [asyncio.create_task(scope.__aexit__(None, None, None)) for _ in range(2)]
            await asyncio.wait_for(entered.wait(), timeout=2)
            for _ in range(2):
                exits[0].cancel()
                with pytest.raises(api.ConfigInUseError) as busy:
                    async with api.KmdrEngine():
                        pytest.fail("刷新收尾前不得释放独占权")
                assert busy.value.code == 14 and not any(task.done() for task in exits)
                assert events == ["stop", "drain"] and not session.closed
        finally:
            release.set()
            if exits:
                cancelled, other = await asyncio.gather(*exits, return_exceptions=True)
            else:
                await scope.__aexit__(None, None, None)
        assert isinstance(cancelled, asyncio.CancelledError)
        if failure:
            assert isinstance(other, api.BusinessError) and other.code == 51
        else:
            assert other is None
        stores, connection = ["pool", "accounts", "config"], ["gateway", "session"]
        expected = stores + connection if connection_first else connection + stores
        assert events == ["stop", "drain", "drained", *expected]
        assert session.closed and not context._ready and not context._pending
        async with api.KmdrEngine():
            pass

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_cancel_initialization_and_drain_refreshes_without_waiting_on_each_other(monkeypatch):
    async def exercise():
        before = asyncio.all_tasks()
        events, sessions = [], []
        started, cancelling, draining, drained, finish = (asyncio.Event() for _ in range(5))

        async def pending(client, *, request_slots):
            sessions.append(client._session)
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelling.set()
                await draining.wait()
                await finish.wait()

        async def drain():
            draining.set()
            await cancelling.wait()
            drained.set()
            raise api.BusinessError(51)

        _observe_shutdown(monkeypatch, events, drain)
        monkeypatch.setattr(_gateway, "open_gateway", pending)
        scope = await api.KmdrEngine().__aenter__()
        context = scope._context
        await context.accounts()
        opening = asyncio.create_task(context.gateway(SITE, OPTIONS))
        await started.wait()
        exiting = asyncio.create_task(scope.__aexit__(None, None, None))
        try:
            await asyncio.wait_for(drained.wait(), timeout=2)
            with pytest.raises(api.ConfigInUseError) as busy:
                async with api.KmdrEngine():
                    pytest.fail("初始化尚未回收，不得释放独占权")
            assert busy.value.code == 14 and not exiting.done() and events == ["stop", "drain"]
            assert not sessions[0].closed
        finally:
            draining.set()
            cancelling.set()
            finish.set()
            attempted, closed = await asyncio.gather(opening, exiting, return_exceptions=True)
        assert isinstance(attempted, asyncio.CancelledError)
        assert isinstance(closed, api.BusinessError) and closed.code == 51
        assert events == ["stop", "drain", "session", "accounts", "config"]
        assert sessions[0].closed and not context._ready and not context._pending
        assert asyncio.all_tasks() == before
        async with api.KmdrEngine():
            pass

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
