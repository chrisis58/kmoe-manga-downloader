"""通过真实连接、网关与协议客户端，逐次记录受限模式向内存站点发出的请求。"""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from aiohttp import ClientSession, web

from examples.kmoe_offline import local_site
from kmdr import engine as api
from kmdr.engine._runtime import exclusive
from kmdr.engine._site import gateway
from kmdr.engine._site.mirrors import select_site
from tests.gateway.test_query_origins import BOOK, BUILTIN, CONFIGURED, GUEST, PROBE, UNKNOWN, VOLUMES, MemoryOrigins

BUILTINS = ("https://kxx.moe", BUILTIN, "https://koz.moe", "https://mox.moe")


@pytest.fixture
def site(tmp_path, monkeypatch):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"base_url": CONFIGURED}), encoding="ascii")
    monkeypatch.setattr(exclusive, "_config_path", lambda: target)
    memory = MemoryOrigins()
    memory.unrestricted.update((*BUILTINS, CONFIGURED))

    def dispatch(session, method, url, **options):
        return memory.request(method, url, **options)

    monkeypatch.setattr(ClientSession, "request", dispatch)
    return memory


async def _confirm(engine, origin):
    result = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(origin))
    assert result.changed and not result.warnings


@asynccontextmanager
async def _restricted(tmp_path, *, confirm=True):
    if confirm:
        async with api.KmdrEngine() as engine:
            await _confirm(engine, CONFIGURED)
    policy = api.AccessPolicy(start_dir=str(tmp_path), file_origins=(UNKNOWN,))
    async with api.KmdrEngine(access_policy=policy) as engine:
        await engine.get(api.RestrictedAccess).initialize()
        yield engine


@pytest.mark.parametrize(
    "origin",
    [UNKNOWN, "https://chosen.invalid", "http://chosen.invalid:9443", "//chosen.invalid:9444", "https://kxo.moe:8443", "https://kxo.moe.invalid"],
)
def test_explicit_unknown_or_file_only_origin_is_never_probed(tmp_path, site, origin):
    async def run():
        async with _restricted(tmp_path) as engine:
            with pytest.raises(api.BusinessError) as error:
                await engine.get(api.DefaultLister).list(api.ListRequest(origin + BOOK))
            assert error.value.code == 41

    asyncio.run(run())
    assert not site.calls


@pytest.mark.parametrize("all_down", [False, True])
def test_legacy_preference_is_skipped_even_for_anonymous_queries(tmp_path, site, all_down):
    async def run():
        async with _restricted(tmp_path, confirm=False) as engine:
            lister = engine.get(api.DefaultLister)
            with pytest.raises(api.BusinessError) as error:
                await lister.list(api.ListRequest(CONFIGURED + BOOK))
            assert error.value.code == 41 and not site.calls
            if all_down:
                site.probes.update(dict.fromkeys(BUILTINS, (503, {})))
                with pytest.raises(api.BusinessError) as error:
                    await lister.list(api.ListRequest(BOOK))
                assert error.value.code == 11
            else:
                assert (await lister.list(api.ListRequest(BOOK))).book.url == BOOK

    asyncio.run(run())
    assert not site.for_site(CONFIGURED)
    if all_down:
        assert site.calls == [(origin, "HEAD", PROBE, None, False) for origin in BUILTINS]
    else:
        assert site.for_site(BUILTINS[0]) == [("HEAD", PROBE, None, False), ("GET", BOOK, None, False), ("GET", VOLUMES, GUEST, False)]


@pytest.mark.parametrize(
    ("origin", "probes"),
    [("//CHOSEN.invalid:9443", [CONFIGURED]), ("https://KXO.MOE:443", [BUILTIN]), (BUILTIN, [BUILTIN, CONFIGURED, BUILTINS[0]])],
)
def test_confirmed_mirror_and_builtin_fallback_never_follow_redirect(tmp_path, site, origin, probes):
    for failed in probes[:-1]:
        site.probes[failed] = (302, {"Location": UNKNOWN + PROBE})

    async def run():
        async with _restricted(tmp_path) as engine:
            request = api.ListRequest(origin + BOOK)
            assert (await engine.get(api.DefaultLister).list(request)).book.url == request.url

    asyncio.run(run())
    assert site.calls == [
        *((candidate, "HEAD", PROBE, None, False) for candidate in probes),
        (probes[-1], "GET", BOOK, None, False),
        (probes[-1], "GET", VOLUMES, GUEST, False),
    ]


def test_revocation_while_probing_prevents_next_anonymous_fallback(tmp_path, site):
    async def run():
        async with _restricted(tmp_path) as engine:

            async def revoke(origin):
                assert origin == BUILTIN
                await _confirm(engine, BUILTIN)

            site.on_probe = revoke
            site.probes[BUILTIN] = (503, {})
            with pytest.raises(api.BusinessError) as error:
                await engine.get(api.DefaultLister).list(api.ListRequest(BUILTIN + BOOK))
            assert error.value.code == 51

    asyncio.run(run())
    assert site.calls == [(BUILTIN, "HEAD", PROBE, None, False)]


def test_cached_gateway_checks_each_actual_target_after_revocation(tmp_path, site):
    async def run():
        async with _restricted(tmp_path) as engine:
            options = api.ConnectionOptions()
            selected = await select_site(engine._context, options)
            cached = selected.credential_gateway()
            assert cached is await engine._context.gateway(CONFIGURED, options)
            await _confirm(engine, BUILTIN)
            credential = SimpleNamespace(cookies={"fixture": "fake-only"})
            for call in (
                lambda: cached.raw.probe_mirror(),
                lambda: cached.search_for("示例"),
                lambda: cached.book_details_for(BOOK),
                lambda: cached.login_checked("fiction", "placeholder"),
                lambda: cached.account_for(credential=credential),
                lambda: cached.refer_source_for("b1", "v1", credential=credential),
            ):
                with pytest.raises(api.BusinessError) as error:
                    await call()
                assert error.value.code == 51
            assert site.calls == [(CONFIGURED, "HEAD", PROBE, None, False)]
            assert (await engine.get(api.DefaultLister).list(api.ListRequest(BOOK))).book.url == BOOK

    asyncio.run(run())
    assert site.for_site(CONFIGURED) == [("HEAD", PROBE, None, False)]
    assert site.for_site(BUILTIN)[-1] == ("GET", VOLUMES, GUEST, False)


@pytest.mark.parametrize("during_retry", [False, True])
def test_anonymous_details_recheck_before_guest_cookie_or_retry(tmp_path, site, monkeypatch, during_retry):
    async def run():
        async with _restricted(tmp_path) as engine:
            if during_retry:
                site.redirects[CONFIGURED, BOOK, None] = (503, {})

                async def backoff(delay):
                    await _confirm(engine, BUILTIN)

                monkeypatch.setattr(gateway, "sleep", backoff)
            else:
                dispatch = site.request

                @asynccontextmanager
                async def request(method, url, **options):
                    async with dispatch(method, url, **options) as response:
                        yield response
                    if url.path == BOOK:
                        await _confirm(engine, BUILTIN)

                site.request = request

            with pytest.raises(api.BusinessError) as error:
                await engine.get(api.DefaultLister).list(api.ListRequest(BOOK))
            assert error.value.code == 51

    asyncio.run(run())
    assert site.calls == [(CONFIGURED, "HEAD", PROBE, None, False), (CONFIGURED, "GET", BOOK, None, False)]


def test_disconnect_does_not_replay_anonymous_request_after_revocation(tmp_path, monkeypatch):
    monkeypatch.setattr(exclusive, "_config_path", lambda: tmp_path / "config.json")
    calls = []

    async def run():
        async def respond(request):
            calls.append(request.method)
            if request.method == "GET" and calls.count("GET") == 1:
                await _confirm(engine, BUILTIN)
                request.transport.close()
            return web.Response(text='<script>disp_divpage("page", "fixture", "1");</script>')

        app = web.Application()
        app.router.add_route("*", "/{route:.*}", respond)
        async with local_site(app) as origin, _restricted(tmp_path, confirm=False) as engine:
            await _confirm(engine, origin)
            with pytest.raises(api.BusinessError) as error:
                await engine.get(api.DefaultCataloger).catalog(api.CatalogRequest("示例"))
            assert error.value.code == 51

    asyncio.run(run())
    assert calls == ["HEAD", "GET"]
