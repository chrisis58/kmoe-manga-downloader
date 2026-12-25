"""5.14/5.15：控制资料响应和实际文件替换，验证账号范围与冲突持续时间。"""

import asyncio
import json
import threading
import time

import pytest

from kmdr import engine as api
from kmdr.engine._config import store as _config
from kmdr.kmoe.errors import ResponseParseError

from .test_refresh import _authenticate, _Station, _status

_A = "fixture-user"
_B = "second"
_PASSWORD = "fixture-password"


@pytest.fixture
def install(target, sample, monkeypatch):
    data = json.loads(sample("pool.utf-8"))
    (row,) = data["cred_pool"]
    row["user_quota"]["update_at"] = time.time()
    data["cred_pool"].append(dict(row, username=_B, cookies={"test-token": _B}))
    target.write_bytes(json.dumps(data).encode("ascii"))
    return lambda: _Station(monkeypatch)


def _hold_write(monkeypatch):
    entered, release = asyncio.Event(), threading.Event()
    loop, write = asyncio.get_running_loop(), _config._write

    def blocked(locked, payload):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(8), "实际配置写入未被释放"
        write(locked, payload)

    monkeypatch.setattr(_config, "_write", blocked)
    return entered, release


async def _busy(request):
    with pytest.raises(api.AccountBusyError) as failed:
        await asyncio.wait_for(request, 1)
    assert failed.value.code == 24 and failed.value.hint


async def _assert_conflicts(engine, target, site):
    manager = engine.get(api.DefaultAccountManager)
    config = engine.get(api.DefaultConfigurer)
    accounts = await engine._context.accounts()

    def snapshot():
        return target.read_bytes(), accounts.snapshot(accounts.current()), tuple(map(accounts.snapshot, accounts.members())), len(site.calls)

    before = snapshot()
    await _busy(manager.use(api.AccountRequest(_B)))
    await _busy(config.clear(api.ClearRequest("cookie")))
    await _busy(config.clear(api.ClearRequest("all")))
    await _busy(manager.remove(api.AccountRequest(_A)))
    await _busy(manager.update(api.UpdateAccountRequest(_A, order=-1)))
    await _busy(manager.add(api.AddAccountRequest(_A, _PASSWORD)))
    await _busy(_authenticate(engine, username=_A, password=_PASSWORD))
    assert snapshot() == before


@pytest.mark.parametrize("operation", ["status", "refresh", "cookie", "password"])
def test_conflicting_management_fails_immediately_until_real_write_finishes(install, target, monkeypatch, operation):
    async def run():
        site = install()
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            manager = engine.get(api.DefaultAccountManager)
            gateway = await engine._context.gateway("https://kxx.moe", api.ConnectionOptions())
            a, b = accounts.members()
            if operation == "status":
                updating = _status(engine)
            elif operation == "refresh":
                updating = asyncio.create_task(accounts.refresh_member(a, gateway, needed=None, abort_batch=asyncio.Event()))
            else:
                updating = _authenticate(engine, **({"username": _A, "password": _PASSWORD} if operation == "password" else {}))
            first = await site.next()
            await _assert_conflicts(engine, target, site)
            assert (await manager.list(api.AccountListRequest())).total_available_mb == 32
            # 不同账号的刷新、缓存及执行前预留不应被 A 阻塞。
            other = asyncio.create_task(accounts.refresh_member(b, gateway, needed=None, abort_batch=asyncio.Event()))
            second = await site.next()
            assert second.token == _B
            second.accept(88)
            assert await asyncio.wait_for(other, 2) == ()
            assert accounts.cached().view.available_mb == 16
            async with pool.attempt(b, 2, gateway, 1, 1) as tx:
                assert tx and tx.sent.credential.username == _B
                tx.commit()
            assert accounts.view(b).available_mb == 86

            entered, release = _hold_write(monkeypatch)
            try:
                first.accept(42, "renewed")
                await asyncio.wait_for(entered.wait(), 2)
                assert accounts.cached().view.available_mb == 42
                await _assert_conflicts(engine, target, site)
                assert not updating.done()
            finally:
                release.set()
            await asyncio.wait_for(updating, 3)
            assert (await manager.use(api.AccountRequest(_B))).changed
            assert (await manager.remove(api.AccountRequest(_A))).changed
        async with api.KmdrEngine() as restarted:
            accounts = await restarted._context.accounts()
            assert accounts.cached().view.username == _B and accounts.cached().view.available_mb == 86
            assert [accounts.view(ref).username for ref in accounts.members()] == [_B]

    asyncio.run(run())


def test_cancelled_waiter_does_not_end_busy_interval_and_failure_releases_it(install):
    async def run():
        site = install()
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            first = _status(engine)
            call = await site.next()
            second = _authenticate(engine)
            await site.entered(2)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            await _busy(manager.remove(api.AccountRequest(_A)))
            assert not call.response.done()
            call.response.set_exception(ResponseParseError("PROFILE", "fixture"))
            with pytest.raises(api.BusinessError) as failed:
                await second
            assert failed.value.code == 53 and (await manager.remove(api.AccountRequest(_A))).changed
            assert len(site.calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("change", ["switch", "clear", "reset", "login", "update"])
def test_authentication_waits_for_management_then_rechecks_current_identity(install, target, monkeypatch, change):
    async def run():
        site = install()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            manager = engine.get(api.DefaultAccountManager)
            config = engine.get(api.DefaultConfigurer)
            entered, release = _hold_write(monkeypatch)
            try:
                if change == "switch":
                    writing = asyncio.create_task(manager.use(api.AccountRequest(_B)))
                elif change in ("clear", "reset"):
                    writing = asyncio.create_task(config.clear(api.ClearRequest("cookie" if change == "clear" else "all")))
                elif change == "login":
                    writing = _authenticate(engine, username=_A, password=_PASSWORD)
                    (await site.next()).accept(37, "replacement")
                else:
                    writing = asyncio.create_task(manager.update(api.UpdateAccountRequest(_A, order=99)))
                await asyncio.wait_for(entered.wait(), 2)
                before = len(site.calls)
                first, second = _authenticate(engine), _status(engine)
                await _busy(config.clear(api.ClearRequest("all")))
                assert not first.done() and not second.done() and len(site.calls) == before
            finally:
                release.set()
            await writing
            if change in ("clear", "reset"):
                failures = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 2)
                assert all(isinstance(error, api.BusinessError) and error.code == 21 for error in failures)
                assert len(site.calls) == before and accounts.current() is None
                assert json.loads(target.read_bytes())["cookie"] is None
            else:
                current = await site.next()
                await site.entered(2)
                assert current.token == {"switch": _B, "login": "replacement", "update": "fake-only"}[change]
                current.accept(70)
                auth, status = await asyncio.wait_for(asyncio.gather(first, second), 2)
                assert status == auth.view and status.available_mb == 70 and len(site.calls) == before + 1
                if change == "update":
                    assert status.order == 99
            assert not accounts._writes and not accounts._refreshes._active

    asyncio.run(run())


def test_add_does_not_wait_on_own_registration_and_closing_waits_for_real_save(install, target, monkeypatch):
    async def run():
        site = install()
        engine = await api.KmdrEngine().__aenter__()
        manager = engine.get(api.DefaultAccountManager)
        accounts = await engine._context.accounts()
        entered, release = _hold_write(monkeypatch)
        try:
            adding = asyncio.create_task(manager.add(api.AddAccountRequest("new", _PASSWORD)))
            pending = await site.next()
            await _busy(manager.remove(api.AccountRequest("new")))
            pending.accept(70)
            await asyncio.wait_for(entered.wait(), 2)
            for _ in range(2):
                adding.cancel()
                await _busy(manager.use(api.AccountRequest("new")))
                assert not adding.done()
            closing = asyncio.create_task(engine.__aexit__(None, None, None))
            await asyncio.sleep(0)
            with pytest.raises(api.ConfigInUseError):
                async with api.KmdrEngine():
                    pytest.fail("写入期间提前释放独占")
            assert not closing.done() and accounts._writes
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await adding
        await asyncio.wait_for(closing, 3)
        assert not accounts._writes and not accounts._refreshes._private
        assert json.loads(target.read_bytes())["cred_pool"][-1]["username"] == "new"
        async with api.KmdrEngine() as restarted:
            assert (await restarted.get(api.DefaultAccountManager).use(api.AccountRequest("new"))).changed

    asyncio.run(run())
