"""5.5：通过公开组件操作真实引擎；只替换站点客户端与连接工厂。"""

import asyncio
import json
import logging
import threading
import time
import traceback
from collections import Counter
from dataclasses import FrozenInstanceError

import pytest

from kmdr import engine as api
from kmdr.engine._accounts.pool import CredentialPool
from kmdr.engine._config import store as _config
from kmdr.engine._runtime.context import EngineContext
from kmdr.engine._site import gateway as _gateway
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from kmdr.kmoe.errors import CommunicationError, KmoeError, SiteRejected
from tests.offline_support import SITE


@pytest.fixture
def site(monkeypatch):
    class Client:
        def __init__(self):
            self.selections = []
            self.requests = []
            self.probes = 0

        async def probe_mirror(self, *fallbacks, **kwargs):
            self.probes += 1
            return self.selections[-1][0]

        async def login(self, username, password):
            assert password == "fixture-password"
            self.requests.append(("login", username))
            return {"test-token": username}

        async def account(self, *, cookies):
            token = cookies["test-token"]
            self.requests.append(("account", token))
            if token == "timeout":
                raise CommunicationError("fixture-secret")
            if token == "invalid":
                raise SiteRejected("COOKIE_EXPIRED", "fixture-secret")
            if token == "cancel":
                raise asyncio.CancelledError
            ordinary = None if token == "unknown" else RemoteAllowance(2, 30, 8)
            return AccountProfile("样本", 5, False, ordinary, None, {"test-token": f"{token}-updated"})

    client = Client()

    async def gateway(context, base_url, connection):
        client.selections.append((base_url, connection))
        config = await context.config()
        assert base_url == (SITE if config.confirmed_mirror_origin == SITE else "https://kxx.moe")
        return KmoeGateway(client, request_slots=asyncio.Semaphore(3))

    monkeypatch.setattr(EngineContext, "gateway", gateway)
    return client


def test_lazy_components_share_store_and_pool_with_independent_login(target, site):
    async def run():
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            config = engine.get(api.DefaultConfigurer)
            assert isinstance(manager, api.AccountManager) and isinstance(config, api.Configurer)
            assert engine.get(api.DefaultAccountManager) is manager and engine.get(api.DefaultConfigurer) is config
            assert not target.exists() and not site.selections
            await config.set_base_url(api.SetBaseUrlRequest(SITE))
            assert not site.selections and (await config.read()).base_url == SITE
            context = engine._context
            pool, again = await asyncio.gather(context.pool(), context.pool())
            assert pool is again and isinstance(pool, CredentialPool) and not pool.members()
            accounts = await context.accounts()
            assert (await manager.list(api.AccountListRequest())).accounts == () and not site.selections
            request = api.AddAccountRequest("fixture-A", "fixture-password", note="旧备注", order=3)
            assert (await manager.add(request)).changed
            assert not (await manager.add(request)).changed
            assert site.requests == [("login", "fixture-A"), ("account", "fixture-A")] and site.probes == 1
            assert accounts.current() is None and len(pool.members()) == 1
            before = await manager.list(api.AccountListRequest())
            assert before.total_available_mb == 22 and before.accounts[0].note == "旧备注"
            assert (await manager.use(api.AccountRequest("fixture-A"))).changed
            assert accounts.snapshot(accounts.current()) is accounts.snapshot(pool.members()[0])
            assert accounts.cached().verification is api.Verification.CACHED
            assert (await manager.update(api.UpdateAccountRequest("fixture-A", note="新备注"))).changed
            assert (await manager.update(api.UpdateAccountRequest("fixture-A", order=1))).changed
            after = await manager.list(api.AccountListRequest())
            assert (after.accounts[0].note, after.accounts[0].order) == ("新备注", 1)
            assert (before.accounts[0].note, before.accounts[0].order) == ("旧备注", 3)
            assert not (await manager.update(api.UpdateAccountRequest("missing", order=2))).changed
            assert not (await manager.use(api.AccountRequest("missing"))).changed
            assert not (await manager.remove(api.AccountRequest("missing"))).changed
            assert site.probes == 1 and set(vars(manager)) == set(vars(config)) == {"_context"}
            with pytest.raises(FrozenInstanceError):
                after.accounts[0].note = "不能写回"
            assert "fixture-A-updated" not in repr(after) and b"fixture-password" not in target.read_bytes()
        with pytest.raises(api.BusinessError):
            pool.members()
        async with api.KmdrEngine() as restarted:
            manager = restarted.get(api.DefaultAccountManager)
            config = restarted.get(api.DefaultConfigurer)
            assert await manager.list(api.AccountListRequest()) == after
            assert (await manager.remove(api.AccountRequest("fixture-A"))).changed
            assert not (await manager.list(api.AccountListRequest())).accounts
            assert (await manager.status(api.StatusRequest())).username == "fixture-A"
            assert not (await manager.list(api.AccountListRequest())).accounts
            assert (await config.clear(api.ClearRequest("cookie"))).changed
            with pytest.raises(api.BusinessError) as missing:
                await manager.status(api.StatusRequest())
            assert missing.value.code == 21 and site.probes == 2

    asyncio.run(run())


def test_status_and_pool_refresh_only_save_the_verified_source(target, sample, site):
    data = json.loads(sample("pool.utf-8"))
    data["cookie"] = {"test-token": "separate"}
    target.write_bytes(json.dumps(data).encode("ascii"))

    async def run():
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            manager = engine.get(api.DefaultAccountManager)
            with pytest.raises(api.BusinessError) as missing:
                accounts.cached()
            assert missing.value.code == 21
            current = await manager.status(api.StatusRequest())
            assert current.available_mb == 22 and current.note is None and current.order is None
            assert json.loads(target.read_bytes())["cred_pool"] == data["cred_pool"]
            updated = await manager.refresh(api.AccountListRequest())
            assert updated.total_available_mb == 22 and updated.accounts[0].note == "测试备注"
            assert site.requests == [("account", "separate"), ("account", "fake-only")]
            assert accounts.snapshot(accounts.current()).cookies == {"test-token": "separate-updated"}
            assert accounts.snapshot(accounts.members()[0]).cookies == {"test-token": "fake-only-updated"}
        saved = json.loads(target.read_bytes())
        assert saved["cookie"] == {"test-token": "separate-updated"}
        assert saved["cred_pool"][0]["cookies"] == {"test-token": "fake-only-updated"}

    asyncio.run(run())


def test_listing_refresh_failure_is_local_and_disabled_is_only_forced(target, sample, site, monkeypatch):
    delays = []

    async def record_backoff(delay):
        delays.append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(_gateway, "sleep", record_backoff)
    data = json.loads(sample("pool.utf-8"))
    (source,) = data["cred_pool"]
    for token in ("timeout", "invalid", "disabled", "unknown"):
        status = "disabled" if token == "disabled" else "active"
        data["cred_pool"].append(dict(source, username=token, cookies={"test-token": token}, status=status))
    target.write_bytes(json.dumps(data).encode("ascii"))

    async def run():
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            with pytest.raises(api.BusinessError) as invalid:
                await manager.list(api.AccountListRequest(num_workers=0))
            assert invalid.value.code == 41 and not site.selections
            result = await manager.list(api.AccountListRequest())
            rows = {view.username: view for view in result.accounts}
            assert site.probes == len(site.selections) == 1 and delays == [1, 2]
            assert Counter(site.requests) == {
                ("account", "fake-only"): 1,
                ("account", "timeout"): 3,
                ("account", "invalid"): 1,
                ("account", "unknown"): 1,
            }
            assert rows["timeout"].warnings == rows["invalid"].warnings == (api.Notice.REFRESH_FAILED,)
            assert rows["timeout"].available_mb == 16 and rows["invalid"].status == "invalid"
            assert rows["disabled"].status == "disabled" and rows["fixture-user"].available_mb == 22
            assert not rows["unknown"].quota_known and not result.quota_known and "fixture-secret" not in repr(result)
            site.requests.clear()
            forced = await manager.refresh(api.AccountListRequest())
            assert site.probes == len(site.selections) == 2 and delays == [1, 2, 1, 2]
            assert Counter(site.requests) == {
                ("account", "fake-only-updated"): 1,
                ("account", "timeout"): 3,
                ("account", "invalid"): 1,
                ("account", "disabled"): 1,
                ("account", "unknown-updated"): 1,
            }
            refreshed = {view.username: view for view in forced.accounts}
            assert refreshed["timeout"].warnings == refreshed["invalid"].warnings == (api.Notice.REFRESH_FAILED,)
            assert refreshed["timeout"].available_mb == 16 and refreshed["invalid"].status == "invalid"
            assert refreshed["disabled"].status == "active" and refreshed["unknown"].available_mb == 22
            assert forced.total_available_mb == 82 and "fixture-secret" not in repr(forced)

    asyncio.run(run())


def test_cancelled_member_does_not_leave_other_requests_in_background(target, sample, site, monkeypatch):
    data = json.loads(sample("pool.utf-8"))
    (source,) = data["cred_pool"]
    data["cred_pool"].append(dict(source, username="other", cookies={"test-token": "cancel"}))
    original = json.dumps(data).encode("ascii")
    target.write_bytes(original)

    async def run():
        started = asyncio.Event()
        finished = asyncio.Event()
        account = site.account

        async def controlled(*, cookies):
            if cookies["test-token"] == "cancel":
                await started.wait()
                return await account(cookies=cookies)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                finished.set()

        monkeypatch.setattr(site, "account", controlled)
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(manager.refresh(api.AccountListRequest(num_workers=2)), 3)
            assert finished.is_set()
        assert target.read_bytes() == original

    asyncio.run(run())


@pytest.mark.parametrize("name", ["ambiguous", "damaged-json", "damaged-encoding"])
def test_bad_history_refuses_component_operations_before_selection_or_save(target, sample, site, name):
    original = sample(name)
    target.write_bytes(original)

    async def run():
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            manager = engine.get(api.DefaultAccountManager)
            with pytest.raises(api.BusinessError) as read:
                await config.read()
            with pytest.raises(api.BusinessError) as refresh:
                await manager.status(api.StatusRequest())
            with pytest.raises(api.BusinessError) as reset:
                await config.clear(api.ClearRequest("all"))
            assert read.value.code == refresh.value.code == reset.value.code == 11
            assert not site.selections
        assert target.read_bytes() == original

    asyncio.run(run())


def test_settings_partial_success_never_publicly_exposes_connection(target, sample, site):
    target.write_bytes(sample("pool.utf-8"))
    proxy = "http://example:fixture-secret@proxy.invalid:1234"
    explicit = "http://temporary:another-secret@proxy.invalid:1234"

    async def run():
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            old = await config.read()
            settings = (("proxy", proxy), ("retry", 3), ("retry", "0"), ("format", "MOBI"), ("num_workers", "4"), ("callback", "fixture-secret"))
            assert (await config.set_options(api.SetOptionsRequest(settings))).changed
            with pytest.raises(api.BusinessError) as invalid:
                await config.set_options(api.SetOptionsRequest((("dest", str(target.parent)), ("num_workers", 0), ("format", "epub"))))
            assert invalid.value.code == 41 and invalid.value.diagnostic == "num_workers"
            view = await config.read()
            assert old.retry == 2 and old.dest == "C:/离线下载/样本书"
            assert (view.dest, view.retry, view.format, view.num_workers) == (str(target.parent), 0, "mobi", 4)
            assert view.proxy_display == "已设置" and view.callback_configured and not site.selections
            manager = engine.get(api.DefaultAccountManager)
            for connection in (api.ConnectionOptions(), api.ConnectionOptions(proxy=explicit, fake_ua=True), api.ConnectionOptions()):
                result = await manager.status(api.StatusRequest(connection))
                assert "fixture-secret" not in repr((view, result, connection)) and "another-secret" not in repr((view, result, connection))
            assert [options.proxy for _, options in site.selections] == [proxy, explicit, proxy]
            assert [options.fake_ua for _, options in site.selections] == [False, True, False]
            assert json.loads(target.read_bytes())["option"]["proxy"] == proxy
        async with api.KmdrEngine() as restarted:
            config = restarted.get(api.DefaultConfigurer)
            assert await config.read() == view
            assert (await config.unset(api.UnsetRequest("proxy"))).changed
            assert not (await config.unset(api.UnsetRequest("proxy"))).changed
            assert (await config.read()).proxy_display is None and (await config.read()).retry == 0
            assert (await config.clear(api.ClearRequest("option"))).changed
            assert await config.read() == api.ConfigView(SITE)
            assert (await config.clear(api.ClearRequest("cookie"))).changed
            assert len((await restarted.get(api.DefaultAccountManager).list(api.AccountListRequest())).accounts) == 1
            assert (await config.clear(api.ClearRequest("all"))).changed
            assert not (await restarted._context.pool()).members()
        assert json.loads(target.read_bytes()) == dict.fromkeys(("option", "base_url", "username", "cookie", "cred_pool"))

    asyncio.run(run())


@pytest.mark.parametrize(
    ("key", "value"),
    [("num_workers", True), ("retry", -1), ("retry", "x"), ("format", "pdf"), ("dest", "missing"), ("proxy", " "), ("callback", ""), ("extra", 1)],
)
def test_invalid_setting_reports_validation_failure_without_mutation(target, sample, key, value):
    original = sample("mirror.gbk")
    target.write_bytes(original)

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as failed:
                await engine.get(api.DefaultConfigurer).set_options(api.SetOptionsRequest(((key, value),)))
            assert failed.value.code == 41 and failed.value.__context__ is None
        assert target.read_bytes() == original

    asyncio.run(run())


@pytest.mark.parametrize("operation", ["status", "refresh", "set", "update"])
def test_failed_replace_keeps_result_and_original_file(target, sample, site, monkeypatch, operation):
    original = sample("pool.gbk")
    target.write_bytes(original)

    def denied(src, dst):
        raise PermissionError("fixture-secret")

    async def run():
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            with monkeypatch.context() as blocked:
                blocked.setattr(_config.os, "replace", denied)
                if operation == "status":
                    result = await manager.status(api.StatusRequest())
                    assert result.available_mb == 22
                elif operation == "refresh":
                    result = await manager.refresh(api.AccountListRequest())
                    assert result.total_available_mb == 22
                elif operation == "set":
                    config = engine.get(api.DefaultConfigurer)
                    result = await config.set_options(api.SetOptionsRequest((("retry", 0),)))
                    assert result.changed and (await config.read()).retry == 0
                else:
                    result = await manager.update(api.UpdateAccountRequest("fixture-user", note="变更"))
                    assert result.changed
                assert result.warnings == (api.Notice.SAVE_FAILED,) and "fixture-secret" not in repr(result)
                assert target.read_bytes() == original
        assert target.read_bytes() != original

    asyncio.run(run())


def test_config_and_account_writes_use_one_locked_target(target, sample, monkeypatch):
    target.write_bytes(sample("pool.utf-8"))
    write = _config._write
    pending = threading.Event()
    writes = []

    async def run():
        entered = asyncio.Event()
        loop = asyncio.get_running_loop()

        def blocked(locked, payload):
            writes.append((locked.path, json.loads(payload)))
            if len(writes) == 1:
                loop.call_soon_threadsafe(entered.set)
                assert pending.wait(5)
            write(locked, payload)

        monkeypatch.setattr(_config, "_write", blocked)
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            manager = engine.get(api.DefaultAccountManager)
            await engine._context.accounts()
            first = asyncio.create_task(config.set_options(api.SetOptionsRequest((("retry", 0),))))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                second = asyncio.create_task(manager.update(api.UpdateAccountRequest("fixture-user", note="新备注")))
                await asyncio.sleep(0)
                assert len(writes) == 1 and not second.done()
            finally:
                pending.set()
            assert all(result.changed and not result.warnings for result in await asyncio.gather(first, second))
        assert [path for path, _ in writes] == [target, target]
        assert writes[0][1]["cred_pool"][0]["note"] == "测试备注"
        saved = json.loads(target.read_bytes())
        assert saved == writes[1][1] and saved["option"]["retry"] == 0 and saved["cred_pool"][0]["note"] == "新备注"

    asyncio.run(run())


@pytest.mark.parametrize("source", ["status", "refresh"])
@pytest.mark.parametrize("checks", [1, 2], ids=["restart-immediately", "verify-again"])
def test_serial_convergence_shares_verified_quota_across_restart(target, sample, site, monkeypatch, source, checks):
    data = json.loads(sample("pool.utf-8"))
    data["cookie"] = {"test-token": "A"}
    (member,) = data["cred_pool"]
    member["cookies"] = {"test-token": "B"}
    member["user_quota"].update(total=80, used=8, unsynced_usage=0, update_at=time.time())
    target.write_bytes(json.dumps(data).encode("ascii"))
    final = "B" if source == "status" else "A"
    sent = []

    async def account(*, cookies):
        sent.append(cookies["test-token"])
        quota = RemoteAllowance(1, 50, 8 if len(sent) == 1 else 20)
        return AccountProfile("同一账号", 4, False, quota, None, {"test-token": final})

    monkeypatch.setattr(site, "account", account)

    async def observe(engine):
        listing = await engine.get(api.DefaultAccountManager).list(api.AccountListRequest())
        (row,) = listing.accounts
        try:
            cached = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
        except api.BusinessError as error:
            # 保留每个阶段的实际结果，一并核对重启前后是否发生回退。
            return row, listing.total_available_mb, error.code
        assert cached.verification is api.Verification.CACHED
        return row, listing.total_available_mb, cached.view

    async def run():
        snapshots = []
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            before = await manager.list(api.AccountListRequest())
            if source == "status":
                first = await manager.status(api.StatusRequest())
            else:
                (first,) = (await manager.refresh(api.AccountListRequest())).accounts
            snapshots.append(await observe(engine))
            latest = first
            if checks == 2:
                latest = await manager.status(api.StatusRequest())
                snapshots.append(await observe(engine))
            saved = json.loads(target.read_bytes())
        async with api.KmdrEngine() as restarted:
            snapshots.append(await observe(restarted))

        assert sent == (["A"] if source == "status" else ["B"]) + [final] * (checks - 1)
        assert site.probes == checks and before.total_available_mb == before.accounts[0].available_mb == 72
        assert first.available_mb == 42 and latest.available_mb == (42 if checks == 1 else 30)
        expected = [first, latest] if checks == 1 else [first, latest, latest]
        assert snapshots == [(view, view.available_mb, view) for view in expected]
        assert all((row.note, row.order) == ("测试备注", 2) for row, _, _ in snapshots)
        (saved_member,) = saved["cred_pool"]
        assert saved["username"] == saved_member["username"] == "fixture-user"
        assert saved["cookie"] == saved_member["cookies"] == {"test-token": final}
        assert saved_member["user_quota"]["used"] == (8 if checks == 1 else 20)

    asyncio.run(run())


@pytest.mark.parametrize("username", [None, "__FROM_COOKIE__", "fixture-user"])
def test_serial_convergence_requires_stable_name_and_same_cookie(target, sample, site, monkeypatch, username):
    data = json.loads(sample("pool.utf-8"))
    data["username"] = username
    data["cookie"] = {"test-token": "A"}
    (member,) = data["cred_pool"]
    member["user_quota"]["update_at"] = time.time()
    member["cookies"] = {"test-token": "B"}
    # 真名相同但凭证不同、占位名相同、另一用户同凭证，均不能仅凭部分字段合并。
    data["cred_pool"].append(dict(member, username="other", cookies={"test-token": "C"}, note="其他用户"))
    data["cred_pool"].append(dict(member, username="__FROM_COOKIE__", cookies={"test-token": "C"}))
    target.write_bytes(json.dumps(data).encode("ascii"))

    async def account(*, cookies):
        assert cookies == {"test-token": "A"}
        return AccountProfile("fixture-user", 4, False, RemoteAllowance(1, 50, 8), None, {"test-token": "C"})

    monkeypatch.setattr(site, "account", account)

    async def run():
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            before = await manager.list(api.AccountListRequest())
            view = await manager.status(api.StatusRequest())
            assert view.available_mb == 42 and view.note is view.order is None
            assert await manager.list(api.AccountListRequest()) == before
            with pytest.raises(api.BusinessError) as rejected:
                await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            assert rejected.value.code == 21
        saved = json.loads(target.read_bytes())
        assert saved["cred_pool"] == data["cred_pool"] and saved["cookie"] == {"test-token": "C"}
        async with api.KmdrEngine() as restarted:
            assert await restarted.get(api.DefaultAccountManager).list(api.AccountListRequest()) == before
            with pytest.raises(api.BusinessError) as rejected:
                await restarted.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            assert rejected.value.code == 21 and site.probes == 1

    asyncio.run(run())


@pytest.mark.parametrize(("operation", "method"), [("status", "account"), ("add", "login"), ("add", "account")])
@pytest.mark.parametrize("cancel", [False, True], ids=["unmapped", "cancel"])
def test_management_protocol_boundary(target, sample, site, monkeypatch, caplog, operation, method, cancel):
    caplog.set_level(logging.DEBUG)
    original = sample("pool.gbk")
    target.write_bytes(original)
    marker = "fixture-secret-protocol"

    async def fail(*args, **kwargs):
        if cancel:
            raise asyncio.CancelledError
        raise KmoeError(marker)

    monkeypatch.setattr(site, method, fail)

    async def run():
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            with pytest.raises(asyncio.CancelledError if cancel else api.BusinessError) as caught:
                if operation == "status":
                    await manager.status(api.StatusRequest())
                else:
                    await manager.add(api.AddAccountRequest("new-user", "fixture-password"))
            if not cancel:
                error = caught.value
                assert error.code == error.info.code == 51
                assert error.__context__ is error.__cause__ is None
                assert marker not in repr((str(error), error, error.info, error.args, vars(error)))
                assert marker not in "".join(traceback.format_exception(type(error), error, error.__traceback__))
        assert marker not in caplog.text and target.read_bytes() == original

    asyncio.run(run())


@pytest.mark.parametrize("operation", ["list", "refresh"])
def test_management_protocol_failure_stays_local(target, sample, site, monkeypatch, caplog, operation):
    caplog.set_level(logging.DEBUG)
    data = json.loads(sample("pool.utf-8"))
    (first,) = data["cred_pool"]
    data["cred_pool"].append(dict(first, username="other", cookies={"test-token": "ok"}))
    target.write_bytes(json.dumps(data).encode("ascii"))
    account = site.account
    marker = "fixture-secret-protocol"

    async def verify(*, cookies):
        if cookies == first["cookies"]:
            raise KmoeError(marker)
        return await account(cookies=cookies)

    monkeypatch.setattr(site, "account", verify)

    async def run():
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            result = await getattr(manager, operation)(api.AccountListRequest(num_workers=1))
            failed, success = result.accounts
            assert failed.warnings == (api.Notice.REFRESH_FAILED,) and failed.status == "active" and failed.available_mb == 16
            assert not success.warnings and success.available_mb == 22 and result.total_available_mb == 38
            assert not result.warnings and marker not in repr(result)
            saved = json.loads(target.read_bytes())
            assert saved["cookie"] == first["cookies"] and saved["cred_pool"][0] == first
            assert saved["cred_pool"][1]["cookies"] == {"test-token": "ok-updated"}
        assert marker not in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize("recover", [False, True], ids=["persistent-failure", "recovered"])
def test_dirty_prefix_retry_reports_validation_and_save_failure(target, sample, monkeypatch, caplog, recover):
    caplog.set_level(logging.DEBUG)
    original = sample("mirror.gbk")
    target.write_bytes(original)
    attempts = []
    replace = _config.os.replace
    marker = "fixture-secret-storage"

    def reject_then_replace(src, dst):
        attempts.append(dst)
        if not recover or len(attempts) <= 2:
            raise PermissionError(marker)
        replace(src, dst)

    monkeypatch.setattr(_config.os, "replace", reject_then_replace)

    async def run():
        retry = api.SetOptionsRequest((("retry", 0),))
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            with pytest.raises(api.BusinessError) as invalid:
                await config.set_options(api.SetOptionsRequest((("retry", 0), ("num_workers", 0), ("format", "mobi"))))
            error = invalid.value
            assert error.code == 41 and error.diagnostic == "num_workers" and error.__context__ is error.__cause__ is None
            assert error.hint == error.info.hint and "保存失败" in error.hint
            assert marker not in repr((error, error.info)) and attempts == [target] and target.read_bytes() == original
            view = await config.read()
            assert view.retry == 0 and view.num_workers is view.format is None
            second = await config.set_options(retry)
            assert second.warnings == (api.Notice.SAVE_FAILED,) and attempts == [target] * 2 and target.read_bytes() == original
            third = await config.set_options(retry)
            assert attempts == [target] * 3
            if recover:
                assert not third.warnings and json.loads(target.read_bytes())["option"]["retry"] == 0
                clean = await config.set_options(retry)
                assert not clean.changed and not clean.warnings and attempts == [target] * 3
            else:
                assert third.warnings == (api.Notice.SAVE_FAILED,) and target.read_bytes() == original
        assert len(attempts) == (3 if recover else 4)
        async with api.KmdrEngine() as restarted:
            settings = await restarted.get(api.DefaultConfigurer).read()
            assert settings.retry == (0 if recover else 2) and marker not in caplog.text
            if not recover:
                assert target.read_bytes() == original

    asyncio.run(run())
