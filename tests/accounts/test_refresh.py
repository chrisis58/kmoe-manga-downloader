"""用内存站点控制每份真实增强网关请求的响应顺序；不替换验证、缓存或存储。"""

import asyncio
import gc
import json
import threading
import time
import weakref
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest
from aiohttp import ClientHttpProxyError

from kmdr import engine as api
from kmdr.engine._accounts.refresh import Refreshes
from kmdr.engine._config import store as _config
from kmdr.engine._site import connection as _connection
from kmdr.engine._site import gateway as _gateway
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from kmdr.kmoe.errors import CommunicationError, KmoeError, ResponseParseError, SiteRejected

_BUILTIN = "https://kxx.moe"
_OTHER = "https://second.kmdr.invalid"
_PROXY = "http://fixture-proxy.invalid:8080"


class _Call:
    def __init__(self, token, origin, proxy):
        self.token = token
        self.origin = origin
        self.proxy = proxy
        self.response = asyncio.get_running_loop().create_future()
        self.finishing = asyncio.Event()
        self.finish = asyncio.Event()
        self.finish.set()

    def accept(self, balance=40, token=None):
        amount = RemoteAllowance(1, balance, 0) if balance is not None else None
        self.response.set_result(AccountProfile("样本账号", 3, False, amount, None, {"test-token": token or self.token}))


class _Station:
    def __init__(self, monkeypatch):
        self.calls = []
        self.pending = asyncio.Queue()
        self.joined = asyncio.Queue()
        self.events = []
        self.issued = "new"
        station = self

        class Session:
            def __init__(self, *, proxy, **kwargs):
                self.proxy = proxy

            async def close(self):
                station.events.append("session-closed")

        class Client:
            def __init__(self, session, base_url, *, before_credentials):
                self.origin = base_url
                self.session = session

            async def probe_mirror(self, *fallbacks, **kwargs):
                station.events.append("probe")
                return self.origin

            async def login(self, username, password):
                assert password == "fixture-password"
                return {"test-token": station.issued}

            async def account(self, *, cookies):
                call = _Call(cookies["test-token"], self.origin, self.session.proxy)
                station.calls.append(call)
                station.pending.put_nowait(call)
                try:
                    return await call.response
                finally:
                    call.finishing.set()
                    await call.finish.wait()
                    station.events.append("request-finished")

        run = Refreshes.run

        async def observe(store, *args, **kwargs):
            # 仅记录到达时刻；真正的等价判断、任务创建和等待均执行生产逻辑。
            station.joined.put_nowait(None)
            return await run(store, *args, **kwargs)

        monkeypatch.setattr(Refreshes, "run", observe)
        monkeypatch.setattr(_connection, "ClientSession", Session)
        monkeypatch.setattr(_connection, "KmoeClient", Client)

    async def next(self):
        return await asyncio.wait_for(self.pending.get(), 3)

    async def entered(self, count):
        for _ in range(count):
            await asyncio.wait_for(self.joined.get(), 3)


@pytest.fixture
def station(monkeypatch, target, sample):
    def install(*, fresh=True, extra=False, separate=False):
        data = json.loads(sample("pool.utf-8"))
        (row,) = data["cred_pool"]
        data["option"]["proxy"] = _PROXY
        if fresh:
            row["user_quota"]["update_at"] = time.time()
        if extra:
            data["cred_pool"].append(dict(row, username="second", cookies={"test-token": "second"}))
        if separate:
            data["cookie"] = {"test-token": "separate"}
        target.write_bytes(json.dumps(data).encode("ascii"))
        return _Station(monkeypatch)

    return install


def _status(engine):
    return asyncio.create_task(engine.get(api.DefaultAccountManager).status(api.StatusRequest()))


def _authenticate(engine, **kwargs):
    return asyncio.create_task(engine.get(api.DefaultAuthenticator).authenticate(api.AuthRequest(**kwargs)))


def test_each_completed_member_notifies_only_its_own_caller_before_final_summary(station):
    async def run():
        site = station(extra=True)
        observed = []
        updated = asyncio.Event()

        def display(view):
            observed.append(view)
            updated.set()
            raise RuntimeError("展示失败不应影响刷新")

        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            request = api.AccountListRequest(2, on_refresh=display)
            assert "display" not in repr(request)
            assert len((await manager.list(request)).accounts) == 2 and not observed and not site.calls
            listing = asyncio.create_task(manager.refresh(request))
            calls = {call.token: call for call in (await site.next(), await site.next())}
            other = []
            cancelled = asyncio.create_task(manager.refresh(api.AccountListRequest(2, on_refresh=other.append)))
            await site.entered(4)
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            calls["second"].response.set_exception(ResponseParseError("PROFILE_RESPONSE_INVALID", "虚构解析失败"))
            await asyncio.wait_for(updated.wait(), 3)
            assert not listing.done() and len(observed) == 1 and type(observed[0]) is api.AccountView
            assert observed[0].username == "second" and observed[0].warnings == (api.Notice.REFRESH_FAILED,)
            with pytest.raises(FrozenInstanceError):
                observed[0].status = "modified"
            calls["fake-only"].accept(55)
            result = await listing
            assert not other and observed == list(reversed(result.accounts)) and len(site.calls) == 2
            assert not result.warnings and "fake-only" not in repr(observed) and "虚构解析失败" not in repr(observed)
            callback = weakref.ref(display)
            del display, request
            gc.collect()  # 排除异常回溯中的临时引用；引擎仍然活跃，不能持有这个回调。
            assert callback() is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("diagnostic", "expected"),
    [
        (None, ()),
        ("PROFILE_USER_TOTAL_MISSING", (api.Notice.PROFILE_USER_TOTAL_MISSING,)),
        ("PROFILE_QUOTA_INCOMPLETE", (api.Notice.INCOMPLETE_METADATA,)),
        ("private-upstream-marker", ()),
    ],
)
def test_profile_diagnostics_survive_pool_add_and_refresh_without_inference(station, diagnostic, expected):
    async def run():
        site = station()
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            assert not (await manager.add(api.AddAccountRequest("fixture-user", None))).changed
            with pytest.raises(api.BusinessError) as missing:
                await manager.add(api.AddAccountRequest("new-member", None))
            assert missing.value.code == 43 and not site.events

            def resolve(call):
                call.response.set_result(AccountProfile(None, 3, False, None, None, {"test-token": call.token}, diagnostic))

            adding = asyncio.create_task(manager.add(api.AddAccountRequest("new-member", "fixture-password")))
            resolve(await site.next())
            added = await adding
            assert added.changed and added.warnings == expected
            updates = []
            refreshing = asyncio.create_task(manager.refresh(api.AccountListRequest(1, on_refresh=updates.append)))
            (await site.next()).accept(0)  # 普通非 VIP 账号，不缺资料，余额为零不是解析失败。
            resolve(await site.next())
            result = await refreshing
            assert tuple(updates) == result.accounts and not result.warnings
            ordinary, unknown = result.accounts
            assert ordinary.available_mb == 0 and not ordinary.warnings
            assert unknown.available_mb is None and unknown.warnings == expected
            assert "private-upstream-marker" not in repr((result, updates, added)) and len(site.calls) == 3

    asyncio.run(run())


def test_shared_online_refresh_survives_waiter_cancellation_and_allows_cached_reads(station, target):
    async def run():
        site = station()
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            cancelled = _status(engine)
            pending = await site.next()
            auth = _authenticate(engine, connection=api.ConnectionOptions(proxy=_PROXY))
            forced = asyncio.create_task(manager.refresh(api.AccountListRequest()))
            await site.entered(3)
            cached = await asyncio.wait_for(engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest()), 2)
            listing = await asyncio.wait_for(manager.list(api.AccountListRequest()), 2)
            assert cached.view.available_mb == listing.total_available_mb == 16
            assert len(site.calls) == 1 and site.events.count("probe") == 3
            cancelled.cancel()
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert not pending.response.done() and not auth.done() and not forced.done()
            pending.accept(42, "renewed")
            result, rows = await asyncio.wait_for(asyncio.gather(auth, forced), 3)
            assert result.verification is api.Verification.ONLINE and result.view == rows.accounts[0]
            assert rows.total_available_mb == 42 and cached.view.available_mb == 16 and len(site.calls) == 1
            assert json.loads(target.read_bytes())["cookie"] == {"test-token": "renewed"}

    asyncio.run(run())


@pytest.mark.parametrize("different", ["origin", "proxy", "agent", "preflight", "temporary"])
def test_non_equivalent_requests_serialize_then_use_latest_credentials(station, different):
    async def run():
        site = station()
        async with api.KmdrEngine() as engine:
            first = _status(engine)
            original = await site.next()
            if different == "origin":
                await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(_OTHER))
            options = api.ConnectionOptions(proxy="http://other.invalid" if different == "proxy" else None, fake_ua=different == "agent")
            second = _authenticate(engine, connection=options, for_download=different == "preflight", auto_save=different != "temporary")
            await site.entered(2)
            assert len(site.calls) == 1 and not second.done()
            original.accept(41, "rotated")
            later = await site.next()
            assert original.token == "fake-only" and later.token == "rotated"
            assert original.origin == _BUILTIN and later.origin == (_OTHER if different == "origin" else _BUILTIN)
            assert original.proxy == _PROXY and later.proxy == (options.proxy or _PROXY)
            later.accept(33)
            assert (await first).available_mb == 41 and (await second).view.available_mb == 33
            current = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            assert current.view.available_mb == (41 if different == "temporary" else 33)
            assert len(site.calls) == 2

    asyncio.run(run())


@pytest.mark.parametrize("still_needed", [False, True])
def test_conditional_list_rechecks_freshness_after_mandatory_validation(station, still_needed):
    async def run():
        site = station(fresh=False)
        async with api.KmdrEngine() as engine:
            first = _status(engine)
            pending = await site.next()
            listing = asyncio.create_task(engine.get(api.DefaultAccountManager).list(api.AccountListRequest()))
            await site.entered(2)
            assert len(site.calls) == 1 and not listing.done()
            pending.accept(None if still_needed else 40, "renewed")
            if still_needed:
                extra = await site.next()
                assert extra.token == "renewed"
                extra.accept(36)
            assert (await first).quota_known != still_needed
            rows = await asyncio.wait_for(listing, 3)
            assert rows.total_available_mb == (36 if still_needed else 40)
            assert len(site.calls) == (2 if still_needed else 1)

    asyncio.run(run())


def test_distinct_accounts_parallel_and_cancelled_batch_never_kills_shared_status(station):
    async def run():
        site = station(extra=True)
        async with api.KmdrEngine() as engine:
            listing = asyncio.create_task(engine.get(api.DefaultAccountManager).refresh(api.AccountListRequest(num_workers=2)))
            a, b = await site.next(), await site.next()
            calls = {call.token: call for call in (a, b)}
            assert set(calls) == {"fake-only", "second"}
            other = _status(engine)
            await site.entered(3)
            calls["second"].response.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(listing, 3)
            assert not calls["fake-only"].response.done()
            calls["fake-only"].accept(50)
            assert (await other).available_mb == 50 and len(site.calls) == 2

    asyncio.run(run())


def test_shared_failure_retries_and_old_completion_cannot_remove_replacement(station, monkeypatch):
    async def run():
        site = station()
        original = Refreshes._finished
        delayed = []

        def delay_first_completion(store, identity, task):
            if not delayed:
                delayed.append((store, identity, task))
            else:
                original(store, identity, task)

        monkeypatch.setattr(Refreshes, "_finished", delay_first_completion)
        async with api.KmdrEngine() as engine:
            first, second = _status(engine), _status(engine)
            call = await site.next()
            await site.entered(2)
            call.response.set_exception(ResponseParseError("PROFILE", "fixture-secret"))
            results = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 3)
            assert all(isinstance(result, api.BusinessError) and result.code == 53 for result in results)
            assert len(site.calls) == 1 and len(delayed) == 1
            third = _status(engine)
            retry = await site.next()
            original(*delayed[0])
            fourth = _status(engine)
            await site.entered(2)
            assert len(site.calls) == 2
            retry.accept(38)
            assert (await third).available_mb == (await fourth).available_mb == 38

    asyncio.run(run())


@pytest.mark.parametrize("gateway_first", [False, True, "password", "cancelled-password"])
def test_shutdown_drains_refresh_before_connection_in_either_order(station, gateway_first):
    async def run():
        site = station()
        baseline = asyncio.all_tasks()
        engine = await api.KmdrEngine().__aenter__()
        if gateway_first in ("password", "cancelled-password"):
            request = _authenticate(engine, username="fixture-user", password="fixture-password")
        else:
            request = _authenticate(engine) if gateway_first else _status(engine)
        call = await site.next()
        call.finish.clear()
        if gateway_first == "cancelled-password":
            request.cancel()
            await asyncio.wait_for(call.finishing.wait(), 3)
            request.cancel()
        accounts = await engine._context.accounts()
        gateway = await engine._context.gateway(_BUILTIN, api.ConnectionOptions(proxy=_PROXY))
        manager = engine.get(api.DefaultAccountManager)
        closing = asyncio.create_task(engine.__aexit__(None, None, None))
        try:
            # 口令请求也可能在退出任务启动前就已经进入 finally；不要取消尚未执行的 __aexit__。
            await asyncio.sleep(0)
            assert accounts._refreshes._stopped
            await asyncio.wait_for(call.finishing.wait(), 3)
            assert "session-closed" not in site.events and not closing.done()
            for _ in range(2):
                closing.cancel()
                await asyncio.sleep(0)
                assert not closing.done() and "session-closed" not in site.events
            with pytest.raises(api.BusinessError) as held:
                await accounts.authenticate(api.AuthRequest(), gateway)
            with pytest.raises(api.BusinessError) as public:
                await manager.status(api.StatusRequest())
            assert held.value.code == public.value.code == 11 and len(site.calls) == 1
        finally:
            call.finish.set()
            results = await asyncio.wait_for(asyncio.gather(request, closing, return_exceptions=True), 3)
        assert all(isinstance(result, asyncio.CancelledError) for result in results)
        assert site.events == ["probe", "request-finished", "session-closed"]
        await accounts.close_refreshes()
        assert asyncio.all_tasks() == baseline

    asyncio.run(run())


def test_shutdown_waits_for_save_after_the_last_waiter_left(station, target, monkeypatch):
    async def run():
        site = station()
        baseline = asyncio.all_tasks()
        entered, release = asyncio.Event(), threading.Event()
        loop, write = asyncio.get_running_loop(), _config._write

        def block_write(locked, payload):
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
            write(locked, payload)
            site.events.append("saved")

        monkeypatch.setattr(_config, "_write", block_write)
        engine = await api.KmdrEngine().__aenter__()
        waiter = _status(engine)
        call = await site.next()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert not call.response.done()
        call.accept(36, "saved")
        await asyncio.wait_for(entered.wait(), 3)
        closing = asyncio.create_task(engine.__aexit__(None, None, None))
        try:
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert not closing.done() and "session-closed" not in site.events
        finally:
            release.set()
            await asyncio.wait_for(closing, 3)
        assert site.events[-2:] == ["saved", "session-closed"]
        assert json.loads(target.read_bytes())["cookie"] == {"test-token": "saved"}
        assert asyncio.all_tasks() == baseline

    asyncio.run(run())


def _expired():
    return SiteRejected("COOKIE_EXPIRED", "fixture-secret")


async def _login(engine, site, token, balance):
    # 5.14 禁止公开写入抢占在线验证。先验立即报忙，再在存储合并点注入已验证的换代结果，
    # 保留成功、失败、降级和 ABA 晚到时的第二道防线；仍通过真实网关完成口令验证。
    with pytest.raises(api.AccountBusyError):
        await _authenticate(engine, username="fixture-user", password="fixture-password")
    site.issued = token
    login = _authenticate(engine, username="fixture-user", password="fixture-password", auto_save=False)
    call = await site.next()
    assert call.token == token
    call.accept(balance)
    result = await asyncio.wait_for(login, 3)
    assert result.view.available_mb == balance
    accounts = await engine._context.accounts()
    account = accounts._resolve(result.account)
    account.temporary = False
    accounts._temporary.discard(account)
    accounts._save_login(account, account.credential, explicit=True)
    await accounts.save()


async def _assert_current(engine, token, balance):
    accounts = await engine._context.accounts()
    cached = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
    member = accounts.members()[0]
    value = accounts.snapshot(cached.account)
    assert value is accounts.snapshot(member) is accounts.snapshot(accounts.current())
    assert value.cookies == {"test-token": token} and cached.view.available_mb == balance
    assert (cached.view.note, cached.view.order) == ("测试备注", 2)


@pytest.mark.parametrize("phase", ["response", "handoff", "degrade"])
def test_old_success_or_preflight_cannot_restore_invalid_identity(station, target, monkeypatch, phase):
    async def run():
        site = station()
        at_handoff, resume = asyncio.Event(), asyncio.Event()
        original = Refreshes.run

        async def delay_handoff(*args, **kwargs):
            value = await original(*args, **kwargs)
            at_handoff.set()
            await resume.wait()
            return value

        if phase == "handoff":
            monkeypatch.setattr(Refreshes, "run", delay_handoff)
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            cached = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            sent = accounts.capture(cached.account)
            first = _authenticate(engine, for_download=phase == "degrade")
            call = await site.next()
            second = _authenticate(engine, for_download=phase == "degrade")
            await site.entered(2)
            assert sent.credential.cookies == {"test-token": call.token}
            if phase == "handoff":
                call.accept(40)
                await asyncio.wait_for(at_handoff.wait(), 3)
            assert (await accounts.invalidate(sent)).changed
            assert not (await accounts.invalidate(sent)).changed
            invalid_bytes = target.read_bytes()
            if phase == "response":
                call.accept(99, "unusable")
            elif phase == "degrade":
                call.response.set_exception(ResponseParseError("PROFILE", "fixture-secret"))
            resume.set()
            results = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 3)
            assert all(isinstance(error, api.BusinessError) and error.code == 21 for error in results)
            assert target.read_bytes() == invalid_bytes and len(site.calls) == 1
            with pytest.raises(api.BusinessError):
                accounts.snapshot(cached.account)
            with pytest.raises(api.BusinessError):
                accounts.capture(accounts.current())
        saved = json.loads(target.read_bytes())
        assert saved["cred_pool"][0]["status"] == "invalid"
        assert saved["cookie"] == saved["cred_pool"][0]["cookies"] == {"test-token": "fake-only"}
        async with api.KmdrEngine() as restarted:
            accounts = await restarted._context.accounts()
            current = accounts.view(accounts.current())
            assert current.status == "invalid" and current.available_mb == (40 if phase == "handoff" else 16)
            with pytest.raises(api.BusinessError):
                await restarted.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            with pytest.raises(api.BusinessError) as invalid:
                await _authenticate(restarted, for_download=True)
            assert invalid.value.code == 21 and len(site.calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("old_reply", ["success", "expired", "parse"])
@pytest.mark.parametrize("back_to_original", [False, True])
def test_credential_change_rejects_stale_response_and_notification_even_after_aba(station, target, old_reply, back_to_original):
    async def run():
        site = station()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            cached = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            sent = accounts.capture(cached.account)
            first = _authenticate(engine, for_download=old_reply == "parse")
            call = await site.next()
            second = _authenticate(engine, for_download=old_reply == "parse")
            await site.entered(2)
            assert len(site.calls) == 1 and call.token == "fake-only"
            await _login(engine, site, "new", 27)
            token, balance = "new", 27
            if back_to_original:
                token, balance = call.token, 32
                await _login(engine, site, token, balance)
            updated = target.read_bytes()
            if old_reply == "success":
                call.accept(99, "stale")
            else:
                call.response.set_exception(_expired() if old_reply == "expired" else ResponseParseError("PROFILE", "fixture-secret"))
            results = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 3)
            for error in results:
                assert isinstance(error, api.BusinessError) and error.code == 10 and error.hint == "账号凭证已变化，请重新验证"
                assert error.__context__ is error.__cause__ is None
            assert not (await accounts.invalidate(sent)).changed
            with pytest.raises(api.BusinessError):
                accounts.capture(cached.account)
            assert updated == target.read_bytes() and len(site.calls) == 2 + back_to_original
            await _assert_current(engine, token, balance)
        async with api.KmdrEngine() as restarted:
            await _assert_current(restarted, token, balance)
            assert not (await (await restarted._context.accounts()).invalidate(sent)).changed

    asyncio.run(run())


@pytest.mark.parametrize("adopt_login", [False, True])
@pytest.mark.parametrize("late_expired", [False, True])
def test_converging_sources_discard_other_inflight_result(station, adopt_login, late_expired):
    async def run():
        site = station(separate=True)
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            login_before, pool_before = accounts.capture(accounts.current()), accounts.capture(accounts.members()[0])
            status = _status(engine)
            current = await site.next()
            listing = asyncio.create_task(engine.get(api.DefaultAccountManager).refresh(api.AccountListRequest()))
            member = await site.next()
            assert (current.token, member.token) == ("separate", "fake-only")
            winning, losing = (current, member) if adopt_login else (member, current)
            winning.accept(42, losing.token)
            winner = await asyncio.wait_for(status if adopt_login else listing, 3)
            assert (winner if adopt_login else winner.accounts[0]).available_mb == 42
            if late_expired:
                losing.response.set_exception(_expired())
            else:
                losing.accept(99, "stale")
            if adopt_login:
                result = await listing
                assert result.total_available_mb == 42 and not result.accounts[0].warnings
            else:
                with pytest.raises(api.BusinessError) as changed:
                    await status
                assert changed.value.code == 10
            for obsolete in (login_before, pool_before):
                assert not (await accounts.invalidate(obsolete)).changed
            await _assert_current(engine, losing.token, 42)
        async with api.KmdrEngine() as restarted:
            await _assert_current(restarted, losing.token, 42)

    asyncio.run(run())


def test_revalidated_same_cookie_does_not_accept_previous_generation(station):
    async def run():
        site = station()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            sent = accounts.capture(accounts.current())
            old = _status(engine)
            initial = await site.next()
            assert (await accounts.invalidate(sent)).changed
            force = asyncio.create_task(engine.get(api.DefaultAccountManager).refresh(api.AccountListRequest()))
            recovery = await site.next()
            assert initial.token == recovery.token
            recovery.accept(32)
            assert (await force).total_available_mb == 32
            initial.response.set_exception(_expired())
            with pytest.raises(api.BusinessError) as outdated:
                await old
            assert outdated.value.code == 10 and not (await accounts.invalidate(sent)).changed
            await _assert_current(engine, initial.token, 32)
        async with api.KmdrEngine() as restarted:
            await _assert_current(restarted, initial.token, 32)

    asyncio.run(run())


@pytest.fixture
def backoffs(monkeypatch):
    delays = []

    async def wait(delay):
        delays.append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(_gateway, "sleep", wait)
    return delays


def _communication(status):
    return CommunicationError("fixture-secret", status=status)


@pytest.mark.parametrize("status", [403, 407])
@pytest.mark.parametrize("prior", [0, 1, 2])
def test_preflight_proxy_refusal_never_grants_degraded_access(status, prior, target, sample, monkeypatch, backoffs):
    """在 CONNECT 处拒绝，贯穿协议、增强网关、预检消费者，不直接注入业务码。"""
    before = sample("pool.utf-8")
    target.write_bytes(before)
    calls = []

    class Session:
        def __init__(self, *, proxy, **kwargs):
            assert proxy == _PROXY

        def request(self, method, url, **kwargs):
            assert method == "GET" and url.path == "/my.php" and kwargs["cookies"] == {"test-token": "fake-only"}
            calls.append(url)
            raise ClientHttpProxyError(SimpleNamespace(real_url=url), (), status=503 if len(calls) <= prior else status, message="fixture-secret")

        async def close(self):
            pass

    async def probe(client, *args, **kwargs):
        return _BUILTIN

    monkeypatch.setattr(_connection, "ClientSession", Session)
    monkeypatch.setattr(_connection.KmoeClient, "probe_mirror", probe)

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as caught:
                await _authenticate(engine, for_download=True, connection=api.ConnectionOptions(proxy=_PROXY))
            assert caught.value.info == api.BusinessError(51).info and caught.value.__context__ is caught.value.__cause__ is None
            assert len(calls) == prior + 1 and backoffs == [1, 2][:prior]
            await _assert_current(engine, "fake-only", 16)

    asyncio.run(run())
    assert target.read_bytes() == before


@pytest.mark.parametrize("last", [None, 408, 429, 500, 502, 503, 504, "parse"])
def test_download_degradation_only_belongs_to_one_operation(station, target, backoffs, last):
    async def run():
        site = station()
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            existing = accounts.snapshot(accounts.current())
            first = _authenticate(engine, for_download=True)
            call = await site.next()
            second = _authenticate(engine, for_download=True)
            await site.entered(2)
            cached = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            assert cached.view.available_mb == 16 and not cached.warnings
            for code in (503, None):
                call.response.set_exception(_communication(code))
                call = await site.next()
            call.response.set_exception(ResponseParseError("PROFILE", "fixture-secret") if last == "parse" else _communication(last))
            a, b = await asyncio.wait_for(asyncio.gather(first, second), 3)
            assert a.account is not b.account and a.account is not cached.account
            for auth in (a, b):
                assert auth.verification is api.Verification.DEGRADED and auth.warnings == (api.Notice.DEGRADED,)
                assert auth.view.available_mb is auth.view.user_quota.remaining_mb is auth.view.last_sync is None
                assert not accounts.view(auth.account).quota_known and not accounts.capture(auth.account).credential.quota_known
                assert accounts.snapshot(auth.account).cookies == existing.cookies and "fixture-secret" not in repr(auth)
            assert all(call.token == "fake-only" for call in site.calls) and backoffs == [1, 2] and len(site.calls) == 3
            assert accounts.snapshot(cached.account) is accounts.snapshot(accounts.current()) is existing
            assert target.read_bytes() == before
            normal = _authenticate(engine)
            again = await site.next()
            assert again.token == "fake-only"
            again.accept(35)
            verified = await normal
            assert verified.verification is api.Verification.ONLINE and verified.view.available_mb == 35
            assert not accounts.view(a.account).quota_known and accounts.view(cached.account).available_mb == 35
            assert (await accounts.invalidate(accounts.capture(a.account))).changed
            for ref in (a.account, b.account, cached.account, verified.account):
                with pytest.raises(api.BusinessError):
                    accounts.snapshot(ref)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        (401, 51),
        (403, 51),
        (404, 51),
        (302, 51),
        ("unknown", 51),
        ("plain", 51),
        ("reject", 51),
        ("restricted", 44),
        ("expired", 21),
        ("cancel", None),
        ("normal", 51),
        ("status", 51),
        ("password", 51),
        ("password-parse", 53),
    ],
)
def test_nontransient_final_error_and_other_operations_never_degrade(station, target, backoffs, case, expected):
    async def run():
        site = station()
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            if case == "status":
                waiting = _status(engine)
            elif case in ("password", "password-parse"):
                waiting = _authenticate(engine, username="fixture-user", password="fixture-password", for_download=True)
            else:
                waiting = _authenticate(engine, for_download=case != "normal")
            for status in (None, 503):
                (await site.next()).response.set_exception(_communication(status))
            final = await site.next()
            errors = {
                "unknown": KmoeError("fixture-secret"),
                "plain": api.BusinessError(51),
                "reject": SiteRejected("OTHER", "fixture-secret"),
                "restricted": SiteRejected("BOOK_RESTRICTED", "fixture-secret"),
                "expired": _expired(),
                "cancel": asyncio.CancelledError(),
                "password-parse": ResponseParseError("PROFILE", "fixture-secret"),
            }
            final.response.set_exception(errors.get(case, _communication(case if isinstance(case, int) else None)))
            if expected is None:
                with pytest.raises(asyncio.CancelledError):
                    await waiting
            else:
                with pytest.raises(api.BusinessError) as failure:
                    await waiting
                assert failure.value.code == expected and "fixture-secret" not in repr(failure.value.info)
                assert failure.value.__context__ is failure.value.__cause__ is None
            assert backoffs == [1, 2] and len(site.calls) == 3
            if case == "expired":
                assert json.loads(target.read_bytes())["cred_pool"][0]["status"] == "invalid"
                with pytest.raises(api.BusinessError) as denied:
                    await _authenticate(engine, for_download=True)
                assert denied.value.code == 21 and len(site.calls) == 3
            else:
                assert target.read_bytes() == before
                await _assert_current(engine, "fake-only", 16)

    asyncio.run(run())


def test_degraded_reference_cannot_follow_changed_credentials_and_does_not_persist(station, target):
    async def run():
        site = station()
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            waiting = _authenticate(engine, for_download=True, auto_save=False)
            (await site.next()).response.set_exception(ResponseParseError("PROFILE", "fixture-secret"))
            degraded = await waiting
            assert not accounts.view(degraded.account).quota_known
        assert target.read_bytes() == before
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            await _assert_current(engine, "fake-only", 16)
            waiting = _authenticate(engine, for_download=True)
            (await site.next()).response.set_exception(ResponseParseError("PROFILE", "fixture-secret"))
            old = await waiting
            sent = accounts.capture(old.account)
            rotation = _status(engine)
            (await site.next()).accept(49, "new")
            assert (await rotation).available_mb == 49
            assert not (await accounts.invalidate(sent)).changed
            with pytest.raises(api.BusinessError):
                accounts.capture(old.account)
            await _assert_current(engine, "new", 49)

    asyncio.run(run())


def test_cookie_only_invalidation_does_not_reappear_as_valid_after_restart(station, target):
    async def run():
        site = station()
        data = json.loads(target.read_bytes())
        data["username"] = None
        target.write_bytes(json.dumps(data).encode("ascii"))
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            actual = accounts.capture(accounts.current())
            waiting = _authenticate(engine, for_download=True)
            old = await site.next()
            assert (await accounts.invalidate(actual)).changed
            old.accept(90)
            with pytest.raises(api.BusinessError) as failure:
                await waiting
            assert failure.value.code == 21
        assert json.loads(target.read_bytes())["cookie"] is None
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            assert accounts.current() is None
            member = accounts.members()[0]
            assert accounts.view(member).status == "active" and accounts.view(member).available_mb == 16

    asyncio.run(run())


@pytest.mark.parametrize("password", [False, True])
def test_no_save_authorization_is_revoked_only_for_actual_sent_credential(station, target, password):
    async def run():
        site = station()
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            login = {"username": "fixture-user", "password": "fixture-password"} if password else {}
            pending = _authenticate(engine, auto_save=False, **login)
            call = await site.next()
            call.accept(50)
            auth = await pending
            sent = accounts.capture(auth.account)
            assert accounts.view(auth.account).available_mb == 50 and sent.credential.cookies == {"test-token": call.token}
            await _assert_current(engine, "fake-only", 16)
            assert target.read_bytes() == before
            assert (await accounts.invalidate(sent)).changed
            with pytest.raises(api.BusinessError):
                accounts.snapshot(auth.account)
            if password:
                assert target.read_bytes() == before and call.token == "new"
                await _assert_current(engine, "fake-only", 16)
            else:
                assert accounts.view(accounts.current()).status == "invalid"

    asyncio.run(run())


@pytest.mark.parametrize("status", ["disabled", "quota_exceeded"])
def test_preflight_degradation_keeps_exhaustion_local_and_respects_disabled_identity(station, target, status):
    async def run():
        site = station()
        data = json.loads(target.read_bytes())
        row = data["cred_pool"][0]
        row["status"] = status
        row["user_quota"]["used"] = row["user_quota"]["total"]
        target.write_bytes(json.dumps(data).encode("ascii"))
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            waiting = _authenticate(engine, for_download=True)
            (await site.next()).response.set_exception(ResponseParseError("PROFILE", "fixture-secret"))
            if status == "disabled":
                with pytest.raises(api.BusinessError) as failed:
                    await waiting
                assert failed.value.code == 53
            else:
                result = await waiting
                assert result.verification is api.Verification.DEGRADED and result.view.available_mb is None
            accounts = await engine._context.accounts()
            assert accounts.view(accounts.current()).status == status and accounts.view(accounts.current()).available_mb == 0
        assert target.read_bytes() == before

    asyncio.run(run())
