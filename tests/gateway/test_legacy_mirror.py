"""历史镜像的偏好与凭证授权分离，只用脱敏历史字节及内存站点。"""

import asyncio
import json
from pathlib import Path

import pytest

from kmdr import engine as api
from kmdr.engine._config import store as _config
from kmdr.engine._site.queries import query_operation
from tests.gateway.test_query_origins import BOOK, LOGIN, PROBE, PROFILE, SIGNED_IN, UNKNOWN, _auth_request, memory

LEGACY = "https://mock.kmdr.invalid"
PRIMARY_BUILTIN = "https://kxx.moe"
BUILTINS = (PRIMARY_BUILTIN, "https://kxo.moe", "https://koz.moe", "https://mox.moe")
OLD_FIELDS = {"option", "base_url", "username", "cookie", "cred_pool"}


@pytest.fixture
def legacy(request, tmp_path):
    site = request.getfixturevalue(memory.__name__)(confirm=False)
    target = tmp_path / "origins.json"
    raw = (Path(__file__).parents[1] / "baseline" / "fixtures" / "config" / "pool.gbk.bin").read_bytes()
    assert json.loads(raw.decode("gbk"))["base_url"] == LEGACY
    target.write_bytes(raw)
    return site, target


async def _outcome(call):
    try:
        await call()
    except api.BusinessError as error:
        return error.code
    return 0


async def _relative_or_absolute_details(engine, link, auth):
    lister = engine.get(api.DefaultLister)
    return await _outcome(lambda: lister.list(api.ListRequest(link), auth))


@pytest.mark.parametrize("flow", ["public", "bound", "status"])
def test_historical_pool_mirror_is_not_an_application_credential_recipient(legacy, flow):
    site, target = legacy
    raw = target.read_bytes()

    async def run():
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            assert (await config.read()).base_url == LEGACY
            authenticator = engine.get(api.DefaultAuthenticator)
            if flow == "status":
                manager = engine.get(api.DefaultAccountManager)
                return await _outcome(lambda: manager.status(api.StatusRequest()))
            link = f"{LEGACY}{BOOK}"
            if flow == "public":
                async with api.shared_auth(authenticator, _auth_request()) as auth:
                    await engine.get(api.DefaultCataloger).catalog(api.CatalogRequest("fixture"), auth)
                    return await _relative_or_absolute_details(engine, link, auth)
            async with query_operation(engine._context, authenticator, _auth_request(), book_url=link) as operation:
                await operation.catalog(api.CatalogRequest("fixture"))
                following = await _outcome(lambda: operation.catalog(api.CatalogRequest()))
                details = await _outcome(lambda: operation.details(api.ListRequest(link)))
                return following, details

    outcome = asyncio.run(run())
    # 先核对实际请求，避免只因错误码（或一次成功登录）误判未传凭证。
    site.no_application_identity(LEGACY)
    old = site.for_site(LEGACY)
    trusted = site.for_site(PRIMARY_BUILTIN)
    if flow == "status":
        assert outcome == 0 and old == []
        assert [(method, path, identity) for method, path, identity, _ in trusted] == [("HEAD", PROBE, None), ("GET", PROFILE, "fake-only")]
        saved = json.loads(target.read_bytes())
        assert saved["base_url"] == LEGACY and saved["cred_pool"][0]["note"] == "测试备注" and set(saved) == OLD_FIELDS
    elif flow == "public":
        assert outcome == 44 and old == [("HEAD", PROBE, None, False), ("GET", BOOK, None, False)]
        # 公开操作会为认证与目录分别匿名探测。表单、签发凭证、资料刷新后的身份不能混为一个标签。
        assert trusted.count(("HEAD", PROBE, None, False)) == 2
        login, profile, search = [request for request in trusted if request[0] != "HEAD"]
        assert login == ("POST", LOGIN, None, True)
        assert profile == ("GET", PROFILE, "fixture-issued", False)
        assert search[1].startswith("/l/") and search == ("GET", search[1], SIGNED_IN, False)
        assert len(trusted) == 5
        assert target.read_bytes() == raw
    else:
        assert outcome == (21, 44) and not trusted and target.read_bytes() == raw
        assert [(method, path) for method, path, _, _ in old if not path.startswith("/l/")] == [("HEAD", PROBE), ("GET", BOOK)]
        assert sum(path.startswith("/l/") for _, path, _, _ in old) == 1


@pytest.mark.parametrize("flow", ["login", "status", "bound-no-book", "public-catalog"])
def test_identity_only_operations_do_not_probe_legacy_preference_when_builtins_fail(legacy, flow):
    site, _ = legacy
    for origin in BUILTINS:
        site.probes[origin] = (503, {})

    async def run():
        async with api.KmdrEngine() as engine:
            auth = engine.get(api.DefaultAuthenticator)
            if flow == "login":
                return await _outcome(lambda: auth.authenticate(_auth_request()))
            if flow == "status":
                return await _outcome(lambda: engine.get(api.DefaultAccountManager).status(api.StatusRequest()))
            if flow == "public-catalog":
                async with api.shared_auth(auth, _auth_request()) as shared:
                    return await _outcome(lambda: engine.get(api.DefaultCataloger).catalog(api.CatalogRequest(), shared))

            async def bound():
                async with query_operation(engine._context, auth, _auth_request()) as operation:
                    await operation.catalog(api.CatalogRequest())

            return await _outcome(bound)

    outcome = asyncio.run(run())
    assert site.for_site(LEGACY) == [] and outcome == 11
    # 只有探测，不发 POST、资料、目录；公开编排的认证任务可在其探测尚未走完时取消。
    assert tuple(dict.fromkeys(origin for origin, _, _, _, _ in site.calls)) == BUILTINS
    assert all((method, path, identity, form) == ("HEAD", PROBE, None, False) for _, method, path, identity, form in site.calls)
    assert len(site.calls) == len(BUILTINS) if flow != "public-catalog" else len(BUILTINS) <= len(site.calls) <= 2 * len(BUILTINS)


def test_normal_settings_save_leaves_legacy_mirror_anonymous_after_reopening(legacy):
    site, target = legacy

    async def run():
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            assert (await config.set_options(api.SetOptionsRequest((("retry", 4),)))).changed
        async with api.KmdrEngine() as engine:
            site.unrestricted.add(LEGACY)
            result = await engine.get(api.DefaultLister).list(api.ListRequest(f"{LEGACY}{BOOK}"))
            assert result.book.url == f"{LEGACY}{BOOK}"
            auth = engine.get(api.DefaultAuthenticator)
            await auth.authenticate(_auth_request())

    asyncio.run(run())
    site.no_application_identity(LEGACY)
    assert any(path == BOOK for _, path, _, _ in site.for_site(LEGACY))
    saved = json.loads(target.read_bytes())
    assert saved["base_url"] == LEGACY and saved["option"]["retry"] == 4 and set(saved) == OLD_FIELDS


async def _confirm(engine, address):
    return await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(address))


async def _status(engine):
    await engine.get(api.DefaultAccountManager).status(api.StatusRequest())


def test_same_value_confirmation_is_explicit_and_survives_reopening(legacy):
    site, _ = legacy

    async def run():
        async with api.KmdrEngine() as engine:
            assert (await _confirm(engine, LEGACY)).changed
            assert not (await _confirm(engine, LEGACY)).changed
        assert not site.calls
        async with api.KmdrEngine() as engine:
            await _status(engine)
            auth = engine.get(api.DefaultAuthenticator)
            async with api.shared_auth(auth, _auth_request()) as shared:
                assert await _relative_or_absolute_details(engine, f"{LEGACY}{BOOK}", shared) == 0

    asyncio.run(run())
    paths = [path for _, path, _, _ in site.for_site(LEGACY)]
    assert paths.count(PROFILE) == 2 and paths.count(LOGIN) == 1 and paths.count(BOOK) == 2
    assert not site.for_site(PRIMARY_BUILTIN)


@pytest.mark.parametrize("rewrite", ["old-reader-writer", "only-address-changes"])
def test_missing_or_mismatched_confirmation_fails_closed_after_rewrite(legacy, rewrite):
    site, target = legacy

    async def run():
        async with api.KmdrEngine() as engine:
            await _confirm(engine, LEGACY)
        stored = json.loads(target.read_bytes())
        if rewrite == "old-reader-writer":
            # 模拟 1.x Config.from_dict 只加载共有字段并由 update 重写；另由 C/T 验证实际历史进程。
            data = {key: value for key, value in stored.items() if key in OLD_FIELDS}
            assert set(data) == OLD_FIELDS
            candidate = LEGACY
        else:
            candidate = UNKNOWN
            data = {**stored, "base_url": candidate}
        target.write_text(json.dumps(data, ensure_ascii=True), encoding="ascii")
        async with api.KmdrEngine() as engine:
            await _status(engine)
            async with api.shared_auth(engine.get(api.DefaultAuthenticator), _auth_request()) as shared:
                outcome = await _relative_or_absolute_details(engine, f"{candidate}{BOOK}", shared)
        return candidate, outcome

    candidate, outcome = asyncio.run(run())
    site.no_application_identity(candidate)
    assert outcome == 44 and any(path == PROFILE for _, path, _, _ in site.for_site(PRIMARY_BUILTIN))


def test_switch_and_clear_revoke_old_custom_source_without_expanding_book_access(legacy):
    site, _ = legacy

    async def run():
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            await _confirm(engine, LEGACY)
            await _confirm(engine, UNKNOWN)
            async with api.shared_auth(engine.get(api.DefaultAuthenticator), _auth_request()) as shared:
                first = await _relative_or_absolute_details(engine, f"{LEGACY}{BOOK}", shared)
                second = await _relative_or_absolute_details(engine, f"{UNKNOWN}{BOOK}", shared)
            assert (await config.clear(api.ClearRequest("all"))).changed
        previous = len(site.calls)
        async with api.KmdrEngine() as engine:
            async with api.shared_auth(engine.get(api.DefaultAuthenticator), _auth_request()) as shared:
                third = await _relative_or_absolute_details(engine, f"{UNKNOWN}{BOOK}", shared)
        return (first, second, third), site.calls[previous:]

    outcomes, cleared = asyncio.run(run())
    site.no_application_identity(LEGACY)
    assert outcomes == (44, 0, 44)
    assert [(method, path, identity, form) for from_site, method, path, identity, form in cleared if from_site == UNKNOWN] == [
        ("HEAD", PROBE, None, False),
        ("GET", BOOK, None, False),
    ]


@pytest.mark.parametrize("unrelated_write", [False, True])
def test_failed_confirmation_is_not_saved_by_close_or_an_unrelated_write(legacy, monkeypatch, unrelated_write):
    site, target = legacy
    before = target.read_bytes()
    writes = []
    original = _config._write

    def fail_once(config_target, payload):
        writes.append(payload)
        if len(writes) == 1:
            raise OSError("fixture write failure")
        original(config_target, payload)

    monkeypatch.setattr(_config, "_write", fail_once)

    async def run():
        async with api.KmdrEngine() as engine:
            result = await _confirm(engine, LEGACY)
            assert result.warnings == (api.Notice.SAVE_FAILED,) and target.read_bytes() == before
            auth = engine.get(api.DefaultAuthenticator)
            await auth.authenticate(_auth_request())  # 即使尚未关闭也不接受失败确认。
            if unrelated_write:
                config = engine.get(api.DefaultConfigurer)
                assert (await config.set_options(api.SetOptionsRequest((("retry", 4),)))).changed
        async with api.KmdrEngine() as engine:
            auth = engine.get(api.DefaultAuthenticator)
            await auth.authenticate(_auth_request())

    asyncio.run(run())
    assert len(writes) == (2 if unrelated_write else 1)
    assert site.for_site(LEGACY) == []
    assert [path for _, path, _, _ in site.for_site(PRIMARY_BUILTIN)].count(LOGIN) == 2
