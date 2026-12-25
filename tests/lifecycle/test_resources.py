"""真实存储与会话的作用域联测；只在 I/O、工厂或关闭边界设置可控停顿。"""

import asyncio
import threading

import pytest
from aiohttp import ClientSession, DummyCookieJar, TCPConnector

from kmdr import engine as api
from kmdr.engine._accounts import store as _accounts
from kmdr.engine._config import store as _config
from kmdr.engine._site import gateway as _gateway

pytestmark = pytest.mark.usefixtures("isolated_target")
SITE = "https://mock.invalid"
DEFAULT = api.ConnectionOptions()


def test_first_config_io_only_after_exclusive_and_shared_across_cancelled_waiter(isolated_target, monkeypatch):
    read, write = _config._read, _config._write
    config_init, account_init = _config.ConfigStore.__init__, _accounts.AccountStore.__init__

    async def exercise():
        loop = asyncio.get_running_loop()
        owner = threading.get_ident()
        reading, release = asyncio.Event(), threading.Event()
        calls = []

        def read_io(target):
            assert threading.get_ident() != owner and target.path == isolated_target
            loop.call_soon_threadsafe(reading.set)
            assert release.wait(timeout=5)
            return read(target)

        def write_io(target, payload):
            assert threading.get_ident() != owner and type(payload) is bytes
            return write(target, payload)

        def construct_config(store, target, data):
            assert asyncio.get_running_loop() is loop
            calls.append("config")
            config_init(store, target, data)

        def construct_accounts(store, config):
            assert asyncio.get_running_loop() is loop
            calls.append("accounts")
            account_init(store, config)

        monkeypatch.setattr(_config, "_read", read_io)
        monkeypatch.setattr(_config, "_write", write_io)
        monkeypatch.setattr(_config.ConfigStore, "__init__", construct_config)
        monkeypatch.setattr(_accounts.AccountStore, "__init__", construct_accounts)
        async with api.KmdrEngine() as scope:
            context = scope._context
            assert not isolated_target.exists() and not reading.is_set()
            waiter = asyncio.create_task(context.config())
            accounts = [asyncio.create_task(context.accounts()) for _ in range(4)]
            try:
                await reading.wait()
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
                with pytest.raises(api.ConfigInUseError):
                    await api.KmdrEngine().__aenter__()
                assert not calls and not isolated_target.exists() and not context._ready
            finally:
                release.set()
            stores = await asyncio.gather(*accounts)
            assert all(store is stores[0] for store in stores)
            assert (await context.config()) is stores[0]._config
            assert calls == ["config", "accounts"] and isolated_target.is_file()
        with pytest.raises(api.BusinessError):
            await context.config()
        assert not context._ready and not context._pending

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))


def test_corrupt_config_load_is_shared_and_retryable(isolated_target, monkeypatch):
    isolated_target.write_bytes(b"{private-demo")
    open_store = _config.ConfigStore.open
    attempts = []

    async def opening(target):
        attempts.append(target)
        return await open_store(target)

    monkeypatch.setattr(_config.ConfigStore, "open", opening)

    async def exercise():
        async with api.KmdrEngine() as scope:
            context = scope._context
            assert not attempts
            errors = await asyncio.gather(context.accounts(), context.accounts(), context.config(), return_exceptions=True)
            assert all(isinstance(e, api.BusinessError) and e.code == 11 for e in errors)
            assert len(attempts) == 1 and "private-demo" not in repr(errors)
            assert not context._ready and not context._pending and isolated_target.read_bytes() == b"{private-demo"
            isolated_target.write_bytes(b"{}")
            recovered = await context.accounts()
            assert recovered is await context.accounts() and len(attempts) == 2
        assert isolated_target.read_bytes() == b"{}"

    asyncio.run(exercise())


def test_shutdown_waits_for_actual_config_io_and_reclaims_late_result(monkeypatch):
    original_read = _config._read
    original_close = _config.ConfigStore.aclose

    async def exercise():
        loop = asyncio.get_running_loop()
        reading, release = asyncio.Event(), threading.Event()
        closed = []

        def blocked(target):
            loop.call_soon_threadsafe(reading.set)
            assert release.wait(timeout=5)
            return original_read(target)

        async def close(store):
            closed.append(store)
            await original_close(store)

        monkeypatch.setattr(_config, "_read", blocked)
        monkeypatch.setattr(_config.ConfigStore, "aclose", close)
        scope = await api.KmdrEngine().__aenter__()
        context = scope._context
        waiter = asyncio.create_task(context.config())
        try:
            await reading.wait()
            exiting = asyncio.create_task(scope.__aexit__(None, None, None))
            with pytest.raises(api.ConfigInUseError):
                await api.KmdrEngine().__aenter__()
            with pytest.raises(api.BusinessError):
                await context.accounts()
            exiting.cancel()
            with pytest.raises(api.ConfigInUseError):
                await api.KmdrEngine().__aenter__()
            assert not exiting.done() and not closed and not context._ready
        finally:
            release.set()
        with pytest.raises(api.BusinessError):
            await waiter
        with pytest.raises(asyncio.CancelledError):
            await exiting
        assert len(closed) == 1 and not context._ready and not context._pending
        async with api.KmdrEngine():
            pass

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))


def test_session_and_gateway_share_effective_connection_only(isolated_target):
    async def exercise():
        async with api.KmdrEngine() as scope:
            context = scope._context
            options = [
                (SITE, DEFAULT),
                ("https://mirror.invalid", DEFAULT),
                (SITE, api.ConnectionOptions(proxy="http://proxy.invalid:8080")),
                (SITE, api.ConnectionOptions(fake_ua=True)),
            ]
            gateways = await asyncio.gather(*(context.gateway(*pair) for pair in options))
            sessions = [await context.session(*pair) for pair in options]
            assert len(set(sessions)) == len(set(gateways)) == len(options)
            assert await context.gateway(SITE, api.ConnectionOptions()) is gateways[0]
            for gateway, session in zip(gateways, sessions):
                assert gateway._request_slots is gateways[0]._request_slots
                assert gateway._client._session is session and not session.closed
                assert isinstance(session.cookie_jar, DummyCookieJar) and not session.trust_env
                assert "Cookie" not in session.headers and "Authorization" not in session.headers
            assert sessions[-1].headers["User-Agent"] != sessions[0].headers["User-Agent"]
            assert not isolated_target.exists()
        assert all(s.closed for s in sessions)
        with pytest.raises(api.BusinessError):
            await context.gateway(SITE, DEFAULT)

    asyncio.run(exercise())


def test_gateway_failure_closes_partial_session_before_shared_retry(monkeypatch):
    created = []
    original = _gateway.open_gateway

    async def unreliable(client, *, request_slots):
        created.append(client._session)
        if len(created) == 1:
            raise api.BusinessError(51)
        return await original(client, request_slots=request_slots)

    monkeypatch.setattr(_gateway, "open_gateway", unreliable)

    async def exercise():
        async with api.KmdrEngine() as scope:
            context = scope._context
            failures = await asyncio.gather(context.gateway(SITE, DEFAULT), context.session(SITE, DEFAULT), return_exceptions=True)
            assert all(isinstance(e, api.BusinessError) and e.code == 51 for e in failures)
            assert len(created) == 1 and created[0].closed and not context._pending
            gateway, session = await asyncio.gather(context.gateway(SITE, DEFAULT), context.session(SITE, DEFAULT))
            assert len(created) == 2 and created[1] is session is gateway._client._session
            assert not session.closed
        assert session.closed

    asyncio.run(exercise())


def test_invalid_origin_retries_without_caching_a_failed_connection(monkeypatch):
    closed = []
    close = ClientSession.close

    async def record(session):
        await close(session)
        closed.append(session)

    monkeypatch.setattr(ClientSession, "close", record)

    async def exercise():
        async with api.KmdrEngine() as scope:
            context = scope._context
            for attempt in (1, 2):
                with pytest.raises(api.BusinessError) as failed:
                    await context.gateway("not-an-origin", DEFAULT)
                assert failed.value.code == 11 and len(closed) == attempt and closed[-1].closed
                assert not context._pending and not context._ready
            assert closed[0] is not closed[1]
            assert not (await context.session(SITE, DEFAULT)).closed
        assert len(closed) == 3 and all(session.closed for session in closed)

    asyncio.run(exercise())


@pytest.mark.parametrize("origin", [SITE, "not-an-origin"], ids=["gateway-51", "client-11"])
def test_shutdown_joins_failed_connection_rollback_before_unlock(origin, monkeypatch):
    close_session, close_connector = ClientSession.close, TCPConnector.close

    async def exercise():
        before = asyncio.all_tasks()
        closing, finish = asyncio.Event(), asyncio.Event()
        sessions, connectors, completed, gateway_calls = [], [], [], []

        async def fail(client, *, request_slots):
            gateway_calls.append(client)
            raise api.BusinessError(51)

        async def record(session):
            sessions.append(session)
            await close_session(session)

        async def pause(connector, *args, **kwargs):
            connectors.append(connector)
            closing.set()
            await finish.wait()
            await close_connector(connector, *args, **kwargs)
            completed.append(connector)

        monkeypatch.setattr(_gateway, "open_gateway", fail)
        monkeypatch.setattr(ClientSession, "close", record)
        monkeypatch.setattr(TCPConnector, "close", pause)
        scope = await api.KmdrEngine().__aenter__()
        context = scope._context
        attempt = asyncio.create_task(context.gateway(origin, DEFAULT))
        tasks = [attempt]
        try:
            await closing.wait()
            assert len(gateway_calls) == int(origin == SITE)
            (initializing,) = context._pending.values()
            (session,), (connector,) = sessions, connectors
            assert session.connector is connector and not context._ready
            exiting = asyncio.create_task(scope.__aexit__(None, None, None))
            tasks.append(exiting)
            # 网关或客户端已经失败，未交付的会话正停在连接器关闭入口。
            done, _ = await asyncio.wait(tasks, timeout=0.05)
            assert not done and not context._running
            for _ in range(2):
                initializing.cancel()
                exiting.cancel()
                with pytest.raises(api.ConfigInUseError) as busy:
                    async with api.KmdrEngine():
                        pytest.fail("未交付的会话仍在关闭，独占权却已释放")
                assert busy.value.code == 14 and not exiting.done() and not initializing.done()
                assert not session.closed and not connector.closed and not completed
            finish.set()
            for task in tasks:
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert session.closed and connector.closed and session.connector is None
            assert sessions == [session] and connectors == completed == [connector]
            assert not context._ready and not context._pending
            async with api.KmdrEngine():
                pass
            assert asyncio.all_tasks() == before
        finally:
            # 即使修前断言失败也放行并回收真实连接器，不把遗漏带进下一例。
            finish.set()
            await scope.__aexit__(None, None, None)
            await asyncio.gather(*tasks, return_exceptions=True)
            for session in sessions:
                if not session.closed:
                    await close_session(session)

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_cancelled_gateway_keeps_cancellation_if_rollback_reports_error(monkeypatch):
    close = ClientSession.close
    sessions = []

    async def interrupt(client, *, request_slots):
        raise asyncio.CancelledError()

    async def close_then_fail(session):
        await close(session)
        sessions.append(session)
        raise api.BusinessError(11)

    monkeypatch.setattr(_gateway, "open_gateway", interrupt)
    monkeypatch.setattr(ClientSession, "close", close_then_fail)

    async def exercise():
        async with api.KmdrEngine() as scope:
            with pytest.raises(asyncio.CancelledError):
                await scope._context.gateway(SITE, DEFAULT)
            assert len(sessions) == 1 and sessions[0].closed
            assert not scope._context._ready and not scope._context._pending

    asyncio.run(exercise())


def test_closing_cancels_pending_gateway_once_and_waits_for_its_finally(monkeypatch):
    async def exercise():
        before = asyncio.all_tasks()
        started, stopping, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sessions = []

        async def interrupted(client, *, request_slots):
            sessions.append(client._session)
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopping.set()
                await finish.wait()

        monkeypatch.setattr(_gateway, "open_gateway", interrupted)
        scope = await api.KmdrEngine().__aenter__()
        context = scope._context
        attempt = asyncio.create_task(context.gateway(SITE, DEFAULT))
        await started.wait()
        exit_task = asyncio.create_task(scope.__aexit__(None, None, None))
        try:
            await stopping.wait()
            for _ in range(2):
                exit_task.cancel()
                with pytest.raises(api.ConfigInUseError):
                    await api.KmdrEngine().__aenter__()
                assert not exit_task.done() and not sessions[0].closed
        finally:
            finish.set()
        for task in (attempt, exit_task):
            with pytest.raises(asyncio.CancelledError):
                await task
        assert sessions[0].closed and not context._pending and not context._ready
        assert asyncio.all_tasks() == before

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_close_error_does_not_skip_other_resources_or_repeat_cleanup(monkeypatch):
    events = []
    accounts_close = _accounts.AccountStore.aclose
    config_close = _config.ConfigStore.aclose

    async def close_accounts(store):
        events.append("accounts")
        await accounts_close(store)

    async def close_config(store):
        events.append("config")
        await config_close(store)

    async def fail(gateway):
        assert not gateway._client._session.closed
        events.append("gateway")
        raise api.BusinessError(11)

    monkeypatch.setattr(_accounts.AccountStore, "aclose", close_accounts)
    monkeypatch.setattr(_config.ConfigStore, "aclose", close_config)
    monkeypatch.setattr(_gateway.KmoeGateway, "aclose", fail)

    async def exercise():
        scope = await api.KmdrEngine().__aenter__()
        await scope._context.accounts()
        session = await scope._context.session(SITE, DEFAULT)
        results = await asyncio.gather(*(scope.__aexit__(None, None, None) for _ in range(3)), return_exceptions=True)
        assert all(isinstance(e, api.BusinessError) for e in results)
        assert events == ["gateway", "accounts", "config"] and session.closed
        async with api.KmdrEngine():
            pass

    asyncio.run(exercise())
