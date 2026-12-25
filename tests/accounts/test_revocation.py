"""用公开认证和关注列表检验授权撤销；仅用存储的实际发送接口模拟已确认失效通知。"""

import asyncio
import gc
import json
import weakref

import pytest

from kmdr import engine as api
from kmdr.engine._accounts.refresh import Refreshes
from kmdr.engine._runtime.context import EngineContext
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from tests.offline_support import SITE

_NAME = "fixture-user"
_LOGIN = {"username": _NAME, "password": "fixture-password"}


class _Site:
    def __init__(self):
        self.profiles = asyncio.Queue()
        self.followed_tokens = []
        self.issued = "issued"
        self.requests = []

    async def probe_mirror(self, *args, **kwargs):
        return SITE

    async def login(self, username, password):
        return {"test-token": self.issued}

    async def account(self, *, cookies):
        future = asyncio.get_running_loop().create_future()
        self.requests.append(cookies["test-token"])
        self.profiles.put_nowait(future)
        return await future

    async def next(self):
        return await asyncio.wait_for(self.profiles.get(), 3)

    async def followed(self, *, cookies):
        self.followed_tokens.append(cookies["test-token"])
        return ()


@pytest.fixture
def setup(target, sample, monkeypatch):
    def install(*, login="A", member="A", username=_NAME):
        data = json.loads(sample("pool.utf-8"))
        data["cookie"] = {"test-token": login}
        data["username"] = username
        data["cred_pool"][0]["cookies"] = {"test-token": member}
        data["_kmdr_confirmed_mirror_origin_v1"] = SITE
        target.write_bytes(json.dumps(data).encode("ascii"))
        site = _Site()
        checked = KmoeGateway(site, request_slots=asyncio.Semaphore(5))

        async def gateway(context, base_url, connection):
            assert base_url == SITE
            return checked

        monkeypatch.setattr(EngineContext, "gateway", gateway)
        return site

    return install


def _auth(engine, **kwargs):
    return asyncio.create_task(engine.get(api.DefaultAuthenticator).authenticate(api.AuthRequest(**kwargs)))


def _answer(future, token, balance=42):
    future.set_result(AccountProfile("同昵称", 4, False, RemoteAllowance(1, balance, 0), None, {"test-token": token}))


async def _follow(engine, auth):
    async def provider():
        return auth

    return await engine.get(api.DefaultCataloger).catalog(api.CatalogRequest(), provider)


async def _denied(engine, site, auth):
    before = site.followed_tokens.copy()
    with pytest.raises(api.BusinessError) as failure:
        await _follow(engine, auth)
    assert failure.value.code == 21 and site.followed_tokens == before


@pytest.mark.parametrize("revoke_first", [False, True])
@pytest.mark.parametrize("early", [False, True])
def test_independent_logins_first_observe_the_same_new_cookie(setup, target, revoke_first, early):
    async def run():
        site = setup()
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            first = _auth(engine, auto_save=False, **_LOGIN)
            one = await site.next()
            second = _auth(engine, auto_save=False, **_LOGIN)
            two = await site.next()
            assert site.requests == ["issued", "issued"]
            if not revoke_first:
                one, two, first, second = two, one, second, first
            _answer(one, "C")
            a = await first
            if early:
                assert (await accounts.invalidate(accounts.capture(a.account))).changed
                _answer(two, "C")
                with pytest.raises(api.BusinessError) as expired:
                    await second
                assert expired.value.code == 21
            else:
                _answer(two, "C", 33)
                b = await second
                assert a.view.available_mb == 42 and b.view.available_mb == 33
                assert (await accounts.invalidate(accounts.capture(b.account))).changed
                await _denied(engine, site, b)
            await _denied(engine, site, a)
        assert target.read_bytes() == before

    asyncio.run(run())


@pytest.mark.parametrize("username", [_NAME, None])
@pytest.mark.parametrize("auto_save", [True, False])
@pytest.mark.parametrize("rotation", [False, True])
def test_late_response_cannot_restore_newly_revoked_temporary_authorization(setup, target, username, auto_save, rotation):
    async def run():
        site = setup(username=username)
        if rotation:
            site.issued = "C"
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            first = _auth(engine, auto_save=False, **_LOGIN)
            one = await site.next()
            second = _auth(engine, auto_save=auto_save, **_LOGIN)
            two = await site.next()
            _answer(one, "C")
            grant = await first
            assert (await accounts.invalidate(accounts.capture(grant.account))).changed
            _answer(two, "D" if rotation else "C")
            with pytest.raises(api.BusinessError) as expired:
                await second
            assert expired.value.code == 21
            await _denied(engine, site, grant)
        assert target.read_bytes() == before
        async with api.KmdrEngine() as restarted:
            accounts = await restarted._context.accounts()
            assert accounts.snapshot(accounts.current()).cookies == {"test-token": "A"}
            assert accounts.view(accounts.members()[0]).available_mb == 16

    asyncio.run(run())


@pytest.mark.parametrize("via_new", [False, True])
def test_add_promotes_temporary_identity_and_ends_old_authorization(setup, via_new):
    async def run():
        site = setup(username=None)
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            manager = engine.get(api.DefaultAccountManager)
            assert (await manager.remove(api.AccountRequest(_NAME))).changed
            first = _auth(engine, auto_save=False, **_LOGIN)
            _answer(await site.next(), "C")
            old = await first
            previous = accounts.capture(old.account)
            adding = asyncio.create_task(manager.add(api.AddAccountRequest(**_LOGIN)))
            _answer(await site.next(), "C", 31)
            assert (await adding).changed
            await _denied(engine, site, old)
            member = accounts.members()[0]
            assert accounts.view(member).available_mb == 31
            assert (await accounts.invalidate(accounts.capture(member) if via_new else previous)).changed is via_new
            await _denied(engine, site, old)
        async with api.KmdrEngine() as restarted:
            accounts = await restarted._context.accounts()
            assert accounts.view(accounts.members()[0]).status == ("invalid" if via_new else "active")
            assert accounts.snapshot(accounts.current()).cookies == {"test-token": "A"}

    asyncio.run(run())


def test_cookie_only_rotated_grants_share_only_the_same_source(setup):
    async def run():
        site = setup(username=None, member="C")
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            grants = []
            for _ in range(2):
                waiting = _auth(engine, auto_save=False)
                _answer(await site.next(), "C")
                grants.append(await waiting)
            assert (await accounts.invalidate(accounts.capture(grants[0].account))).changed
            await _denied(engine, site, grants[1])
            assert accounts.view(accounts.members()[0]).status == "active"
            assert accounts.snapshot(accounts.current()).cookies == {"test-token": "A"}

    asyncio.run(run())


@pytest.mark.parametrize("username", [_NAME, None, "__FROM_COOKIE__"])
def test_shared_rotated_readonly_result_revokes_every_waiter_but_not_source(setup, target, username):
    async def run():
        site = setup(username=username)
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            source = accounts.capture(accounts.current())
            first = _auth(engine, auto_save=False)
            pending = await site.next()
            second = _auth(engine, auto_save=False)
            await asyncio.sleep(0)
            _answer(pending, "C")
            a, b = await asyncio.wait_for(asyncio.gather(first, second), 3)
            assert a.account is not b.account and site.requests == ["A"]
            await _follow(engine, b)
            assert site.followed_tokens == ["C"]
            used = accounts.capture(a.account)
            assert (await accounts.invalidate(used)).changed
            await _denied(engine, site, b)
            await _denied(engine, site, a)
            assert accounts.capture(accounts.current()) == source and target.read_bytes() == before
            assert not (await accounts.invalidate(used)).changed
        assert target.read_bytes() == before

    asyncio.run(run())


@pytest.mark.parametrize("password", [False, True])
@pytest.mark.parametrize("via_readonly", [False, True])
def test_existing_credential_and_readonly_result_revoke_together(setup, target, password, via_readonly):
    async def run():
        site = setup(member="A" if password else "B")
        token = "A" if password else "B"
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            member = accounts.members()[0]
            saved = accounts.capture(member)
            cached = accounts.cached() if password else None
            waiting = _auth(engine, auto_save=False, **(_LOGIN if password else {}))
            _answer(await site.next(), token)
            auth = await waiting
            assert auth.view.available_mb == 42 and accounts.view(member).available_mb == 16
            assert target.read_bytes() == before
            await _follow(engine, auth)
            assert site.followed_tokens == [token]
            sent = accounts.capture(auth.account) if via_readonly else saved
            assert (await accounts.invalidate(sent)).changed
            await _denied(engine, site, auth)
            if cached:
                await _denied(engine, site, cached)
            assert accounts.view(member).status == "invalid"
            assert not (await accounts.invalidate(saved)).changed
        async with api.KmdrEngine() as restarted:
            accounts = await restarted._context.accounts()
            assert accounts.view(accounts.members()[0]).status == "invalid"
            assert accounts.view(accounts.current()).status == ("invalid" if password else "active")
            assert accounts.snapshot(accounts.current()).cookies == {"test-token": "A"}

    asyncio.run(run())


@pytest.mark.parametrize("username", [None, "__FROM_COOKIE__", "other"])
def test_unrelated_readonly_identity_must_not_revoke_member_with_identical_cookie(setup, target, username):
    async def run():
        site = setup(member="B", username=username)
        before = target.read_bytes()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            waiting = _auth(engine, auto_save=False)
            _answer(await site.next(), "B")
            auth = await waiting
            assert (await accounts.invalidate(accounts.capture(auth.account))).changed
            await _denied(engine, site, auth)
            assert accounts.view(accounts.members()[0]).status == "active"
            assert accounts.snapshot(accounts.current()).cookies == {"test-token": "A"}
        assert target.read_bytes() == before

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["status", "refresh", "readonly", "auto", "password", "password-readonly"])
@pytest.mark.parametrize("recover", [False, True])
def test_revoked_or_reissued_destination_rejects_late_success(setup, target, kind, recover):
    async def run():
        site = setup(member="B")
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            accounts = await engine._context.accounts()
            victim = accounts.current() if kind == "refresh" else accounts.members()[0]
            sent = accounts.capture(victim)
            token = sent.credential.cookies["test-token"]
            if kind == "status":
                query = asyncio.create_task(manager.status(api.StatusRequest()))
            elif kind == "refresh":
                query = asyncio.create_task(manager.refresh(api.AccountListRequest()))
            else:
                query = _auth(engine, auto_save="readonly" not in kind, **(_LOGIN if "password" in kind else {}))
            old = await site.next()
            assert site.requests == ["issued" if "password" in kind else "B" if kind == "refresh" else "A"]
            assert (await accounts.invalidate(sent)).changed
            if recover:
                if kind in ("refresh", "password"):
                    # 5.14 不允许管理操作抢占；在合并点注入新代次，继续校验已发请求的晚到结果。
                    with pytest.raises(api.AccountBusyError):
                        await _auth(engine, **_LOGIN)
                    site.issued = token
                    recovery = _auth(engine, auto_save=False, **_LOGIN)
                else:
                    recovery = asyncio.create_task(manager.refresh(api.AccountListRequest()))
                _answer(await site.next(), token, 31)
                if kind in ("refresh", "password"):
                    # 已失效的持久槽不能以只读身份重新授权，注入已知的模拟站点验证结果。
                    with pytest.raises(api.BusinessError) as expired:
                        await recovery
                    assert expired.value.code == 21
                    profile = AccountProfile("同昵称", 4, False, RemoteAllowance(1, 31, 0), None, {"test-token": token})
                    accounts._save_login(accounts._resolve(victim), sent.credential.verified(profile), explicit=True)
                    await accounts.save()
                else:
                    await recovery
            valid_bytes = target.read_bytes()
            _answer(old, token)
            if kind == "refresh":
                result = await query
                assert result.accounts[0].available_mb == (31 if recover else 16)
            else:
                with pytest.raises(api.BusinessError) as failed:
                    await query
                assert failed.value.code == (10 if recover else 21)
            assert target.read_bytes() == valid_bytes and not (await accounts.invalidate(sent)).changed
        async with api.KmdrEngine() as restarted:
            accounts = await restarted._context.accounts()
            member = accounts.view(accounts.members()[0])
            if recover:
                assert member.available_mb == 31 and member.status == "active"
            elif kind == "refresh":
                assert accounts.current() is None and member.available_mb == 16
            else:
                assert member.status == "invalid" and member.available_mb == 16
                assert accounts.snapshot(accounts.current()).cookies == {"test-token": "A"}

    asyncio.run(run())


@pytest.mark.parametrize("password", [False, True])
def test_target_revoked_while_readonly_waiter_is_resuming(setup, monkeypatch, password):
    async def run():
        site = setup(member="B")
        method = "private" if password else "run"
        original = getattr(Refreshes, method)
        captured, release = asyncio.Event(), asyncio.Event()

        async def pause(*args, **kwargs):
            result = await original(*args, **kwargs)
            captured.set()
            await release.wait()
            return result

        monkeypatch.setattr(Refreshes, method, pause)
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            task = _auth(engine, auto_save=False, **(_LOGIN if password else {}))
            _answer(await site.next(), "B")
            await asyncio.wait_for(captured.wait(), 3)
            assert (await accounts.invalidate(accounts.capture(accounts.members()[0]))).changed
            release.set()
            with pytest.raises(api.BusinessError) as expired:
                await task
            assert expired.value.code == 21

    asyncio.run(run())


def test_dropped_and_cancelled_waiters_do_not_keep_rotated_authorization_alive(setup):
    async def run():
        site = setup()
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            first = _auth(engine, auto_save=False)
            pending = await site.next()
            second = _auth(engine, auto_save=False)
            await asyncio.sleep(0)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            _answer(pending, "C")
            result = await second
            ref = weakref.ref(result.account)
            snapshot = weakref.ref(accounts.snapshot(result.account))
            del first, second, result, pending
            await asyncio.sleep(0)
            gc.collect()
            assert ref() is None and snapshot() is None
            assert site.requests == ["A"]

    asyncio.run(run())
