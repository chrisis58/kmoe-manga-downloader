"""从旧版配置字节出发，通过公开组件写回、重开及重置服务凭证。"""

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from kmdr import engine as api
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from tests.compat_accounts.vectors import CONFIRMED, VECTORS
from tests.offline_support import SITE

pytestmark = pytest.mark.usefixtures("private_config")


def _seed(target, payload):
    if os.name == "posix":
        target.parent.chmod(0o700)
    target.write_bytes(payload)
    if os.name == "posix":
        target.chmod(0o600)


def _check_record(target, expected, token):
    raw = target.read_bytes()
    assert raw.isascii()
    record = json.loads(raw.decode("utf-8"))
    assert record == json.loads(raw.decode("gbk"))
    assert record.pop("mcp") == {"access_token": token.value}
    assert record == expected


@pytest.mark.parametrize("shape", VECTORS)
@pytest.mark.parametrize("codec", ["utf-8", "gbk"])
def test_first_use_preserves_historical_config(target, sample, shape, codec):
    raw = sample(f"{shape}.{codec}")
    _seed(target, raw)
    expected = json.loads(raw.decode(codec))
    token = api.ServiceToken("A" * 43)

    async def run():
        async with api.KmdrEngine() as engine:
            settings = await engine.get(api.DefaultConfigurer).read()
            assert settings.dest == "C:/离线下载/样本书" and settings.retry == 2
            assert await engine.get(api.ServiceCredentials).read() is None
        assert target.read_bytes() == raw

        async with api.KmdrEngine() as engine:
            saved, created = await engine.get(api.ServiceCredentials).initialize(token)
            assert created and saved.value == token.value
            assert await engine.get(api.DefaultConfigurer).read() == settings
            _check_record(target, expected, token)

        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            assert (await credentials.read()).value == token.value
            reused, created = await credentials.initialize(api.ServiceToken("_" * 42 + "8"))
            assert not created and reused.value == token.value
        _check_record(target, expected, token)

    asyncio.run(run())


def test_confirmed_mirror_and_business_updates_survive_independent_changes(target):
    _seed(target, VECTORS["pool"])
    token = api.ServiceToken("A" * 43)
    expected = json.loads(CONFIRMED)

    async def run():
        async with api.KmdrEngine() as engine:
            result = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(SITE))
            assert result.changed and not result.warnings
        assert target.read_bytes() == CONFIRMED  # 未启用服务，普通写回不增加节点。

        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            await credentials.initialize(token)
            _check_record(target, expected, token)
            updated = await engine.get(api.DefaultAccountManager).update(api.UpdateAccountRequest("fixture-user", note="更新备注"))
            assert updated.changed and not updated.warnings
            expected["cred_pool"][0]["note"] = "更新备注"
            _check_record(target, expected, token)

        for scope, cleared in (("cookie", {"cookie": None, "username": None}), ("option", {"option": None})):
            async with api.KmdrEngine() as engine:
                result = await engine.get(api.DefaultConfigurer).clear(api.ClearRequest(scope))
                assert result.changed and not result.warnings
                assert (await engine.get(api.ServiceCredentials).read()).value == token.value
            expected.update(cleared)
            _check_record(target, expected, token)

        async with api.KmdrEngine() as engine:
            assert (await engine.get(api.ServiceCredentials).read()).value == token.value
            assert await engine.get(api.DefaultConfigurer).read() == api.ConfigView(SITE)

    asyncio.run(run())


def test_login_and_refresh_keep_service_token_out_of_site_identity(target, monkeypatch):
    _seed(target, CONFIRMED)
    initial = json.loads(CONFIRMED)
    token = api.ServiceToken("A" * 43)
    refreshed = {"test-token": "fixture-refreshed"}
    calls = []

    async def account(*, cookies):
        calls.append(dict(cookies))
        return AccountProfile("离线用户", 4, False, RemoteAllowance(7, 80, 9), None, refreshed)

    async def probe(*fallbacks, **kwargs):
        return SITE

    async def gateway(base_url, connection):
        assert base_url == SITE
        return KmoeGateway(SimpleNamespace(account=account, probe_mirror=probe), request_slots=asyncio.Semaphore(1))

    async def run():
        async with api.KmdrEngine() as engine:
            monkeypatch.setattr(engine._context, "gateway", gateway)
            await engine.get(api.ServiceCredentials).initialize(token)
            await engine.get(api.DefaultConfigurer).clear(api.ClearRequest("cookie"))
            accounts = engine.get(api.DefaultAccountManager)
            assert (await accounts.use(api.AccountRequest("fixture-user"))).changed
            assert (await accounts.status(api.StatusRequest())).available_mb == 71
            assert calls == [initial["cookie"]]
        record = json.loads(target.read_bytes())
        assert record["cookie"] == record["cred_pool"][0]["cookies"] == refreshed
        assert record["option"] == initial["option"]
        async with api.KmdrEngine() as engine:
            assert (await engine.get(api.ServiceCredentials).read()).value == token.value

    asyncio.run(run())


def test_full_reset_removes_credentials_and_allows_new_first_use(target):
    _seed(target, CONFIRMED)
    old = api.ServiceToken("A" * 43)
    new = api.ServiceToken("_" * 42 + "8")
    defaults = dict.fromkeys(("option", "base_url", "username", "cookie", "cred_pool"))

    async def run():
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            await credentials.initialize(old)
            _check_record(target, json.loads(CONFIRMED), old)
            result = await engine.get(api.DefaultConfigurer).clear(api.ClearRequest("all"))
            assert result.changed and not result.warnings
            assert await credentials.read() is None
        assert json.loads(target.read_bytes()) == defaults
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            assert await credentials.read() is None
            saved, created = await credentials.initialize(new)
            assert created and saved.value == new.value
        _check_record(target, defaults, new)

    asyncio.run(run())


@pytest.mark.parametrize(
    "node",
    [
        None,
        [],
        "fixture-invalid",
        {},
        {"access_token": None},
        {"access_token": False},
        {"access_token": ""},
        {"access_token": "fixture-invalid"},
        {"access_token": "fixture-invalid".ljust(43, " ")},
        {"access_token": "非" * 43},
    ],
)
def test_damaged_node_requires_explicit_replacement(target, node):
    expected = json.loads(CONFIRMED)
    original = json.dumps({**expected, "mcp": node}).encode("ascii")
    _seed(target, original)
    token = api.ServiceToken("A" * 43)

    async def run():
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            for operation in (credentials.read, lambda: credentials.initialize(token)):
                with pytest.raises(api.BusinessError) as failed:
                    await operation()
                error = failed.value
                assert error.code == 11 and "kmdr mcp token reset" in error.hint
                assert error.__context__ is None and "fixture-invalid" not in repr((error, error.info))
        assert target.read_bytes() == original

        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            assert (await config.read()).retry == 2
            result = await config.set_options(api.SetOptionsRequest((("retry", 0),)))
            assert result.changed and not result.warnings
        expected["option"]["retry"] = 0
        assert json.loads(target.read_bytes()) == {**expected, "mcp": node}

        async with api.KmdrEngine() as engine:
            await engine.get(api.ServiceCredentials).replace(token)
        async with api.KmdrEngine() as engine:
            assert (await engine.get(api.ServiceCredentials).read()).value == token.value
        _check_record(target, expected, token)

    asyncio.run(run())


@pytest.mark.parametrize("name", ["ambiguous", "damaged-json", "damaged-encoding"])
def test_replacement_cannot_overwrite_unreadable_config(target, sample, name):
    raw = sample(name)
    _seed(target, raw)

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as failed:
                await engine.get(api.ServiceCredentials).replace(api.ServiceToken("A" * 43))
            assert failed.value.code == 11
        assert target.read_bytes() == raw

    asyncio.run(run())
