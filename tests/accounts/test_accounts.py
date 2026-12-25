import asyncio
import json
from copy import copy

import pytest

from kmdr import engine as api
from kmdr.engine._accounts.store import AccountStore
from kmdr.engine._config import store as _config
from kmdr.engine._config.store import ConfigStore
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from kmdr.kmoe.errors import SiteRejected


class _Site:
    """仅替换网关借用的协议客户端，所有请求必须显式带本次 Cookie。"""

    def __init__(self, nickname="测试昵称", total=50):
        self.gateway = KmoeGateway(self, request_slots=asyncio.Semaphore(1))
        self.calls = []
        self.nickname = nickname
        self.total = total
        self.returned = {"test-token": "fixture-renewed"}

    async def login(self, username, password):
        assert password == "fixture-password"
        self.calls.append(("login", username))
        return {"test-token": "fixture-issued"}

    async def account(self, *, cookies):
        self.calls.append(("account", dict(cookies)))
        ordinary = RemoteAllowance(1, self.total, 4) if self.total is not None else None
        return AccountProfile(self.nickname, 3, False, ordinary, None, self.returned)


def test_real_context_loads_one_store_and_rejects_foreign_and_forged_refs(target, sample, monkeypatch):
    original = sample("pool.utf-8")
    other = target.with_name("other.kmdr")
    target.write_bytes(original)
    other.write_bytes(original)
    reads = []
    read = _config._read

    def observed(locked):
        reads.append(locked.path)
        return read(locked)

    monkeypatch.setattr(_config, "_read", observed)

    async def run():
        async with api.KmdrEngine() as first:
            assert not reads
            context = first._context
            a, b, config = await asyncio.gather(context.accounts(), context.accounts(), context.config())
            assert reads == [target] and a is b and isinstance(a, AccountStore) and isinstance(config, ConfigStore)
            login = a.current()
            (member,) = a.members()
            assert login is not member and a.snapshot(login) is a.snapshot(member)
            assert a.view(member).available_mb == 16
            assert not hasattr(login, "cookies") and not hasattr(login, "username")
            with monkeypatch.context() as changed:
                changed.setattr(_exclusive, "_config_path", lambda: other)
                async with api.KmdrEngine() as second:
                    independent = await second._context.accounts()
                    assert independent is not a and independent.snapshot(independent.current()) is not a.snapshot(login)
                    for invalid in (api.AccountRef(), copy(login), independent.current()):
                        with pytest.raises(api.BusinessError) as rejected:
                            a.snapshot(invalid)
                        assert rejected.value.code == 21
                    await independent.clear_login()
                    assert a.snapshot(login) is a.snapshot(member) and target.read_bytes() == original
        with pytest.raises(api.BusinessError):
            a.snapshot(login)
        async with api.KmdrEngine() as restarted:
            fresh = await restarted._context.accounts()
            assert fresh is not a
            with pytest.raises(api.BusinessError):
                fresh.snapshot(login)

    asyncio.run(run())


def test_same_credential_shares_online_updates_without_mutating_previous_views(target, sample):
    target.write_bytes(sample("pool.gbk"))

    async def run():
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            (member,) = accounts.members()
            old_view = accounts.view(member)
            old_snapshot = accounts.snapshot(member)
            site = _Site()
            result = await accounts.authenticate(api.AuthRequest(), site.gateway)
            assert site.calls == [("account", {"test-token": "fake-only"})]
            assert result.verification is api.Verification.ONLINE and not result.warnings
            assert accounts.snapshot(result.account) is accounts.snapshot(member) is accounts.snapshot(accounts.current())
            assert result.view == accounts.view(member) and result.view.available_mb == 46
            assert (result.view.order, result.view.note) == (2, "测试备注")
            assert old_view.available_mb == 16 and old_snapshot.cookies == {"test-token": "fake-only"}
            site.returned.clear()
            assert accounts.snapshot(member).cookies == {"test-token": "fixture-renewed"}
            assert "fixture-renewed" not in repr((result, accounts.snapshot(member)))
        data = json.loads(target.read_bytes())
        assert data["option"] == {"dest": "C:/离线下载/样本书", "retry": 2}
        assert data["base_url"] == "https://mock.kmdr.invalid"
        assert data["cookie"] == data["cred_pool"][0]["cookies"] == {"test-token": "fixture-renewed"}
        async with api.KmdrEngine() as restarted:
            accounts = await restarted._context.accounts()
            (member,) = accounts.members()
            assert accounts.view(member) == result.view == accounts.view(accounts.current())

    asyncio.run(run())


def test_same_name_different_credentials_only_sync_on_successful_autosave(target, sample):
    data = json.loads(sample("pool.utf-8"))
    data["cookie"] = {"test-token": "fixture-separate"}
    original = json.dumps(data).encode("ascii")
    target.write_bytes(original)

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.accounts()
            current = store.current()
            (member,) = store.members()
            assert store.snapshot(current) is not store.snapshot(member)
            assert store.view(current).available_mb is None and store.view(member).available_mb == 16
            site = _Site()
            temporary = await store.authenticate(api.AuthRequest(auto_save=False), site.gateway)
            assert site.calls == [("account", data["cookie"])]
            assert store.view(temporary.account).available_mb == 46
            assert store.snapshot(current).cookies == data["cookie"] and store.view(member).available_mb == 16
            assert target.read_bytes() == original
            result = await store.authenticate(api.AuthRequest(), site.gateway)
            assert site.calls == [("account", data["cookie"])] * 2
            (synced,) = store.members()
            assert store.snapshot(synced) is store.snapshot(current) is store.snapshot(result.account)
            assert (result.view.order, result.view.note) == (2, "测试备注")
            with pytest.raises(api.BusinessError):
                store.snapshot(member)
        saved = json.loads(target.read_bytes())
        assert saved["cookie"] == saved["cred_pool"][0]["cookies"] == site.returned

    asyncio.run(run())


@pytest.mark.parametrize("placeholder", [None, "__FROM_COOKIE__"])
def test_cookie_only_never_joins_pool_by_nickname_placeholder_or_cookie(target, sample, placeholder):
    data = json.loads(sample("cookie-only.utf-8"))
    if placeholder:
        data["username"] = placeholder
    (existing,) = json.loads(sample("pool.utf-8"))["cred_pool"]
    data["cred_pool"] = [dict(existing, username=name, nickname="同名") for name in ("同名", "__FROM_COOKIE__")]
    target.write_bytes(json.dumps(data).encode("ascii"))

    async def run():
        for index, expected in enumerate((data["cookie"], {"test-token": "new-0"})):
            async with api.KmdrEngine() as engine:
                store = await engine._context.accounts()
                initial = store.snapshot(store.current())
                assert initial.username is None and initial.cookies == expected
                assert all(store.snapshot(member) is not initial for member in store.members())
                site = _Site(nickname="同名", total=10 + index)
                site.returned = {"test-token": f"new-{index}"}
                result = await store.authenticate(api.AuthRequest(), site.gateway)
                assert site.calls == [("account", expected)]
                assert store.snapshot(result.account).cookies == site.returned
                assert result.view.username is None and result.view.nickname == "同名" and result.view.available_mb == 6 + index
                assert [store.view(member).available_mb for member in store.members()] == [16, 16]
            saved = json.loads(target.read_bytes())
            assert saved.get("username") is None and saved["cookie"] == site.returned
            assert saved["cred_pool"] == data["cred_pool"]

    asyncio.run(run())


@pytest.mark.parametrize("name", ["cookie-only.gbk", "mirror.utf-8"])
def test_legacy_cookie_only_can_authenticate_again_without_creating_a_member(target, sample, name):
    target.write_bytes(sample(name))

    async def run():
        for expected in ("fake-only", "fixture-renewed"):
            async with api.KmdrEngine() as engine:
                store = await engine._context.accounts()
                site = _Site(nickname=None, total=None)
                result = await store.authenticate(api.AuthRequest(), site.gateway)
                assert site.calls == [("account", {"test-token": expected})]
                assert not result.view.quota_known and result.view.username is None
                assert not store.members() and store.snapshot(result.account).cookies == site.returned
            assert not json.loads(target.read_bytes()).get("cred_pool")

    asyncio.run(run())


@pytest.mark.parametrize("operation", ["clear", "remove"])
def test_explicit_login_auto_save_and_independent_removal(target, operation):
    async def run():
        async with api.KmdrEngine() as engine:
            assert not target.exists()
            store = await engine._context.accounts()
            assert store.current() is None and not store.members()
            site = _Site()
            with pytest.raises(api.BusinessError) as missing:
                await store.authenticate(api.AuthRequest(), site.gateway)
            assert missing.value.code == 21 and not site.calls
            auth = await store.authenticate(api.AuthRequest("fixture-user", "fixture-password"), site.gateway)
            assert site.calls == [("login", "fixture-user"), ("account", {"test-token": "fixture-issued"})]
            assert store.snapshot(auth.account) is store.snapshot(store.current()) is store.snapshot(store.members()[0])
            assert auth.view.username == "fixture-user" and not auth.warnings
            assert "fixture-password" not in repr(auth) and "fixture-renewed" not in repr(auth)
            saved = json.loads(target.read_bytes())
            assert saved["username"] == saved["cred_pool"][0]["username"] == "fixture-user"
            assert saved["cookie"] == saved["cred_pool"][0]["cookies"] == site.returned
            assert b"fixture-password" not in target.read_bytes()
            if operation == "clear":
                assert (await store.clear_login()).changed and store.current() is None
                assert store.snapshot(store.members()[0]).cookies == site.returned
            else:
                assert (await store.remove("fixture-user")).changed and not store.members()
                assert store.snapshot(store.current()).cookies == site.returned
        async with api.KmdrEngine() as restarted:
            store = await restarted._context.accounts()
            if operation == "clear":
                assert store.current() is None and len(store.members()) == 1
                assert store.view(store.members()[0]).username == "fixture-user"
            else:
                assert not store.members() and store.view(store.current()).username == "fixture-user"
                assert store.snapshot(store.current()).cookies == site.returned

    asyncio.run(run())


def test_failed_autosave_is_nonfatal_and_real_context_retries_at_close(target, sample, monkeypatch):
    original = sample("pool.gbk")
    target.write_bytes(original)

    def denied(*args):
        raise PermissionError("fixture-secret")

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.accounts()
            site = _Site()
            with monkeypatch.context() as blocked:
                blocked.setattr(_config.os, "replace", denied)
                result = await store.authenticate(api.AuthRequest(), site.gateway)
            assert result.warnings == (api.Notice.SAVE_FAILED,)
            assert store.snapshot(result.account).cookies == site.returned and result.view.available_mb == 46
            assert "fixture-secret" not in repr(result) and target.read_bytes() == original
        assert json.loads(target.read_bytes())["cookie"] == site.returned

    asyncio.run(run())


def test_explicit_login_reusing_same_final_cookie_preserves_member_identity(target, sample):
    target.write_bytes(sample("pool.utf-8"))

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.accounts()
            (member,) = store.members()
            original = store.current()
            site = _Site()
            site.returned = dict(store.snapshot(member).cookies)
            result = await store.authenticate(api.AuthRequest("fixture-user", "fixture-password"), site.gateway)
            assert store.snapshot(original) is store.snapshot(member) is store.snapshot(result.account)
            assert store.view(member).available_mb == 46
            assert result.view.note == "测试备注" and result.view.order == 2

    asyncio.run(run())


def test_no_automatic_write_until_verified_and_enabled(target, sample):
    original = sample("pool.gbk")
    target.write_bytes(original)

    class Rejected(_Site):
        async def account(self, *, cookies):
            raise SiteRejected("COOKIE_EXPIRED", "fixture-secret")

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.accounts()
            before = store.snapshot(store.current())
            with pytest.raises(api.BusinessError) as failed:
                await store.authenticate(api.AuthRequest("fixture-user", "fixture-password"), Rejected().gateway)
            assert failed.value.code == 21 and "fixture-secret" not in repr(failed.value.info)
            temporary = await store.authenticate(api.AuthRequest("other", "fixture-password", auto_save=False), _Site().gateway)
            assert store.snapshot(temporary.account).username == "other"
            assert store.snapshot(store.current()) is store.snapshot(store.members()[0]) is before
        assert target.read_bytes() == original

    asyncio.run(run())


def test_clear_login_removes_residual_username_without_cookie(target, sample):
    original = json.loads(sample("pool.utf-8"))
    original["cookie"] = None
    target.write_bytes(json.dumps(original).encode("ascii"))

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.accounts()
            assert store.current() is None and (await store.clear_login()).changed
            assert not (await store.clear_login()).changed
        assert json.loads(target.read_bytes()) == dict(original, username=None)

    asyncio.run(run())


@pytest.mark.parametrize("explicit", [False, True], ids=["saved-cookie", "password-login"])
def test_two_sources_converge_without_redirecting_old_refs_to_another_account(target, sample, explicit):
    data = json.loads(sample("pool.utf-8"))
    cookie_a = {"test-token": "fixture-issued"}
    cookie_b = data["cred_pool"][0]["cookies"]
    data["cookie"] = cookie_a
    separate = dict(data["cred_pool"][0], username="different-user", cookies=cookie_b, note="独立记录")
    data["cred_pool"].append(separate)
    target.write_bytes(json.dumps(data).encode("ascii"))

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.accounts()
            old_current = store.current()
            old_member, unrelated = store.members()
            before = store.view(old_current), store.view(old_member), store.view(unrelated)
            original = store.snapshot(old_current), store.snapshot(old_member)
            assert original[0].cookies == cookie_a and original[1].cookies == cookie_b
            site = _Site()
            site.returned = dict(cookie_b)
            request = api.AuthRequest("fixture-user", "fixture-password") if explicit else api.AuthRequest()
            result = await store.authenticate(request, site.gateway)
            expected = [("login", "fixture-user")] if explicit else []
            assert site.calls == [*expected, ("account", cookie_a)]
            member, other = store.members()
            latest = store.snapshot(result.account)
            assert latest is store.snapshot(store.current()) is store.snapshot(member)
            assert latest.cookies == cookie_b and latest.username == "fixture-user"
            assert latest.note == "测试备注" and latest.order == 2 and result.view.available_mb == 46
            assert store.snapshot(other) is store.snapshot(unrelated) and store.snapshot(other) is not latest
            assert store.view(other) == before[2] and before[2].available_mb == 16
            assert (before[0].available_mb, before[1].available_mb) == (None, 16)
            assert original[0].cookies == cookie_a and original[1].cookies == cookie_b
            # 不约定哪一份旧授权继续生效。可解析的只能指向本次同一已验证账号，失效者必须明确拒绝。
            for ref in (old_current, old_member):
                try:
                    resolved = store.snapshot(ref)
                except api.BusinessError as rejected:
                    assert rejected.code == 21
                else:
                    assert resolved is latest
        saved = json.loads(target.read_bytes())
        assert saved["cookie"] == saved["cred_pool"][0]["cookies"] == cookie_b
        assert saved["cred_pool"][1] == separate
        async with api.KmdrEngine() as restarted:
            store = await restarted._context.accounts()
            member, other = store.members()
            assert store.snapshot(store.current()) is store.snapshot(member)
            assert store.view(member) == result.view and store.view(other) == before[2]
            for ref in (old_current, old_member, result.account):
                with pytest.raises(api.BusinessError):
                    store.snapshot(ref)

    asyncio.run(run())
