"""真实网关及协议对内存来源发请求，检查凭证不会越过本次信任边界。"""

import asyncio
import json
from collections import Counter
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from aiohttp import ClientSession

from kmdr import engine as api
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.engine._site.connection import Connection
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.engine._site.queries import query_operation
from kmdr.kmoe.client import KmoeClient

CONFIGURED = "https://chosen.invalid:9443"
BUILTIN = "https://kxo.moe"
UNKNOWN = "https://unrelated.invalid"
BOOK = "/c/b1.htm"
LOGIN, PROFILE, FOLLOW, VOLUMES, PROBE = "/login_act.php", "/my.php", "/myfollow.php", "/data_book.php", "/login.php"
SIGNED_IN = "fixture-verified"
GUEST = "fixture-guest"
RESTRICTED = '<font class="text_bglight_big">為符合要求，此書內容已屏蔽</font>'
DETAIL = '<font class="text_bglight_big">示例</font><input name="bookid" value="b1"><script>Kmoe.book("hash")</script>'


class MemoryOrigins:
    def __init__(self):
        self.calls = []
        self.opens = Counter()
        self.probes = {}
        self.redirects = {}
        self.unrestricted = set()
        self.on_probe = None

    @asynccontextmanager
    async def request(self, method, url, *, allow_redirects, **options):
        assert not allow_redirects
        assert not options.get("auth") and not {"authorization", "cookie"} & {key.lower() for key in options.get("headers", {})}
        origin, path = str(url.origin()), url.path
        cookies = options.get("cookies") or {}
        identity = cookies.get("fixture") or cookies.get("test-token")
        has_form = bool(options.get("data"))
        self.calls.append((origin, method, path, identity, has_form))
        status, headers, text, data, cookie = 200, {}, "", None, None
        if path == PROBE:
            if self.on_probe is not None:
                await self.on_probe(origin)
            status, headers = self.probes.get(origin, (200, {}))
        elif (origin, path, identity) in self.redirects:
            status, headers = self.redirects[origin, path, identity]
        elif path == LOGIN:
            assert method == "POST" and options["data"]["email"] == "fiction" and options["data"]["passwd"] == "placeholder"
            data, cookie = {"msgid": "m100"}, "fixture-issued"
        elif path == PROFILE:
            assert identity in ("fixture-issued", "fake-only")
            text, cookie = '<script>var user_level=1;</script><div id="div_user_nor"></div>', SIGNED_IN
        elif path.startswith("/l/"):
            text = '<script>disp_divpage("page", "fixture", "1");</script>'
        elif path == FOLLOW:
            assert identity == SIGNED_IN
            text = '<tr style="height:36px;"><td></td><td>書名</td></tr>'
        elif path == BOOK:
            if origin in self.unrestricted and identity is None:
                text, cookie = DETAIL, GUEST
            else:
                text = DETAIL if identity == SIGNED_IN else RESTRICTED
        else:
            assert path == VOLUMES and url.query == {"h": "hash"}
            assert identity in (SIGNED_IN, GUEST)
            data = {"voldata": []}

        async def body():
            return text

        async def body_json(**kwargs):
            return data

        yield SimpleNamespace(status=status, headers=headers, cookies=SimpleCookie({"fixture": cookie} if cookie else {}), text=body, json=body_json)

    async def close(self):
        pass

    def for_site(self, origin):
        return [(method, path, identity, form) for seen, method, path, identity, form in self.calls if seen == origin]

    def no_application_identity(self, origin):
        # 同站匿名访问 Cookie 可用于卷页，但未知来源不能接收任何应用身份或登录表单。
        forbidden = [
            (method, path, identity not in (None, GUEST), form)
            for method, path, identity, form in self.for_site(origin)
            if identity not in (None, GUEST) or form or path in {LOGIN, PROFILE, FOLLOW}
        ]
        assert not forbidden


@pytest.fixture
def memory(monkeypatch, tmp_path):
    def setup(configured=CONFIGURED, *, confirm=True):
        target = tmp_path / "origins.json"
        target.write_text(json.dumps({"base_url": configured}), encoding="ascii")
        monkeypatch.setattr(_exclusive, "_config_path", lambda: target)
        site = MemoryOrigins()

        async def no_network(*args, **kwargs):
            pytest.fail("可信来源回归只使用内存站点")

        async def open_memory(cls, origin, options, request_slots, *, before_credentials):
            site.opens[origin] += 1
            client = KmoeClient(site, origin, before_credentials=before_credentials)
            return Connection(site, KmoeGateway(client, request_slots=request_slots))

        monkeypatch.setattr(ClientSession, "_request", no_network)
        monkeypatch.setattr(Connection, "open", classmethod(open_memory))
        if confirm:

            async def enable():
                async with api.KmdrEngine() as engine:
                    result = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(configured))
                    assert result.changed and not result.warnings

            asyncio.run(enable())
            assert not site.calls
        return site

    return setup


def _auth_request():
    return api.AuthRequest("fiction", "placeholder", auto_save=False)


@pytest.mark.parametrize("step", ["login", "profile", "restricted", "volumes"])
def test_switch_during_request_revokes_custom_origin_before_next_send(memory, step):
    site = memory()
    dispatch = site.request

    async def exercise():
        async with api.KmdrEngine() as engine:
            revoked = []

            @asynccontextmanager
            async def request(method, url, **kwargs):
                async with dispatch(method, url, **kwargs) as response:
                    identity = bool(kwargs.get("cookies"))
                    if (step, url.path, identity) in {
                        ("login", PROBE, False),
                        ("profile", LOGIN, False),
                        ("restricted", BOOK, False),
                        ("volumes", BOOK, True),
                    }:
                        changed = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(BUILTIN))
                        assert changed.changed and not changed.warnings
                        revoked.append(len(site.calls))
                    yield response

            site.request = request
            with pytest.raises(api.BusinessError) as blocked:
                if step in ("login", "profile"):
                    await engine.get(api.DefaultAuthenticator).authenticate(_auth_request())
                else:
                    await _query(engine, "public", CONFIGURED + BOOK)
            assert blocked.value.code == (21 if step == "login" else 51) and revoked == [len(site.calls)]

    asyncio.run(exercise())


async def _query(engine, flow, link, *, expected=None):
    authenticator = engine.get(api.DefaultAuthenticator)
    request = api.ListRequest(link)

    async def details(call):
        if expected is None:
            assert (await call()).book.url == link
        else:
            with pytest.raises(api.BusinessError) as blocked:
                await call()
            assert blocked.value.code == expected

    if flow == "public":
        async with api.shared_auth(authenticator, _auth_request()) as auth:
            # 使凭证确实已经取得，验证其不会随公开 Lister 越界。
            await engine.get(api.DefaultCataloger).catalog(api.CatalogRequest("fixture"), auth)
            await details(lambda: engine.get(api.DefaultLister).list(request, auth))
    else:
        async with query_operation(engine._context, authenticator, _auth_request(), book_url=link) as operation:
            await operation.catalog(api.CatalogRequest("fixture"))
            if expected == 44:
                with pytest.raises(api.BusinessError) as denied:
                    await operation.catalog(api.CatalogRequest())
                assert denied.value.code == 21
            else:
                await operation.catalog(api.CatalogRequest())
            await details(lambda: operation.details(request))


@pytest.mark.parametrize("flow", ["public", "bound"])
@pytest.mark.parametrize(
    ("configured", "link", "chosen"),
    [
        (CONFIGURED, "https://CHOSEN.invalid:9443/c/b1.htm", CONFIGURED),
        (CONFIGURED, "//chosen.invalid:9443/c/b1.htm", CONFIGURED),
        (CONFIGURED, "./m/c/b1.htm?from=search#volumes", CONFIGURED),
        (CONFIGURED, "https://KXO.MOE:443/c/b1.htm", BUILTIN),
        ("http://chosen.invalid:80/", "http://CHOSEN.INVALID/c/b1.htm", "http://chosen.invalid"),
    ],
)
def test_trusted_configured_and_builtin_origins_support_authentication(memory, flow, configured, link, chosen):
    site = memory(configured)

    async def run():
        async with api.KmdrEngine() as engine:
            await _query(engine, flow, link)

    asyncio.run(run())
    login_site = f"http://{urlsplit(configured).hostname}" if configured.endswith(":80/") else configured
    if flow == "bound":
        login_site = chosen
    assert [(origin, path) for origin, _, path, _, _ in site.calls if path in {LOGIN, PROFILE}] == [(login_site, LOGIN), (login_site, PROFILE)]
    assert [(path, identity) for _, path, identity, _ in site.for_site(chosen) if path in {BOOK, VOLUMES}] == [
        (BOOK, None),
        (BOOK, SIGNED_IN),
        (VOLUMES, SIGNED_IN),
    ]


@pytest.mark.parametrize("flow", ["public", "bound"])
@pytest.mark.parametrize(
    "unknown",
    [UNKNOWN, "https://kxo.moe.example.invalid", "https://kxo.moe.", "http://kxo.moe", "https://kxo.moe:8443", "https://chosen.invalid"],
)
def test_untrusted_sources_only_probe_and_query_anonymously(memory, flow, unknown):
    site = memory()

    async def run():
        async with api.KmdrEngine() as engine:
            await _query(engine, flow, f"{unknown}{BOOK}", expected=44)

    asyncio.run(run())
    site.no_application_identity(unknown)
    requests = site.for_site(unknown)
    assert [path for _, path, _, _ in requests if not path.startswith("/l/")] == [PROBE, BOOK]
    assert sum(path.startswith("/l/") for _, path, _, _ in requests) == (flow == "bound")
    assert [origin for origin, _, path, _, _ in site.calls if path == LOGIN] == ([CONFIGURED] if flow == "public" else [])


@pytest.mark.parametrize("flow", ["public", "bound"])
def test_unknown_unrestricted_page_can_use_its_own_anonymous_visit_cookie(memory, flow):
    site = memory()
    site.unrestricted.add(UNKNOWN)

    async def run():
        async with api.KmdrEngine() as engine:
            request = api.ListRequest(f"{UNKNOWN}{BOOK}")
            authenticator = engine.get(api.DefaultAuthenticator)
            if flow == "public":
                async with api.shared_auth(authenticator, _auth_request()) as auth:
                    await auth()
                    assert (await engine.get(api.DefaultLister).list(request, auth)).book.url == request.url
            else:
                async with query_operation(engine._context, authenticator, _auth_request(), book_url=request.url) as operation:
                    assert (await operation.details(request)).book.url == request.url

    asyncio.run(run())
    site.no_application_identity(UNKNOWN)
    assert site.for_site(UNKNOWN) == [("HEAD", PROBE, None, False), ("GET", BOOK, None, False), ("GET", VOLUMES, GUEST, False)]


@pytest.mark.parametrize("flow", ["public", "bound"])
@pytest.mark.parametrize("fallback", [CONFIGURED, "https://kxx.moe"])
def test_redirected_probe_does_not_grant_trust_and_uses_actual_trusted_fallback(memory, flow, fallback):
    site = memory()
    impostor = "https://redirected.invalid"
    site.probes[UNKNOWN] = (302, {"Location": f"{impostor}{PROBE}"})
    if fallback != CONFIGURED:
        site.probes[CONFIGURED] = (503, {})

    async def run():
        async with api.KmdrEngine() as engine:
            await _query(engine, flow, f"{UNKNOWN}{BOOK}")

    asyncio.run(run())
    assert site.for_site(UNKNOWN) == [("HEAD", PROBE, None, False)] and site.for_site(impostor) == []
    assert [(path, identity) for _, path, identity, _ in site.for_site(fallback) if path in {BOOK, VOLUMES}] == [
        (BOOK, None),
        (BOOK, SIGNED_IN),
        (VOLUMES, SIGNED_IN),
    ]


@pytest.mark.parametrize("flow", ["public", "bound"])
def test_authenticated_redirect_is_not_followed_to_untrusted_destination(memory, flow):
    site = memory()
    site.redirects[BUILTIN, BOOK, SIGNED_IN] = (302, {"Location": f"{UNKNOWN}{BOOK}"})

    async def run():
        async with api.KmdrEngine() as engine:
            await _query(engine, flow, f"{BUILTIN}{BOOK}", expected=51)

    asyncio.run(run())
    assert site.for_site(UNKNOWN) == []
    assert [(path, identity) for _, path, identity, _ in site.for_site(BUILTIN) if path in {BOOK, VOLUMES}] == [(BOOK, None), (BOOK, SIGNED_IN)]


def test_public_lister_does_not_resolve_auth_for_an_unknown_restricted_page(memory):
    site = memory()

    async def forbidden():
        pytest.fail("陌生来源的详情不得向调用方请求授权")

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as blocked:
                await engine.get(api.DefaultLister).list(api.ListRequest(f"{UNKNOWN}{BOOK}"), forbidden)
            assert blocked.value.code == 44

    asyncio.run(run())
    assert site.calls == [(UNKNOWN, "HEAD", PROBE, None, False), (UNKNOWN, "GET", BOOK, None, False)]


@pytest.mark.parametrize("flow", ["public", "bound"])
def test_interleaved_unknown_and_builtin_choose_independently(memory, flow):
    site = memory()

    async def run():
        waiting, release = asyncio.Event(), asyncio.Event()

        async def pause_unknown(origin):
            if origin == UNKNOWN:
                waiting.set()
                await release.wait()

        site.on_probe = pause_unknown
        async with api.KmdrEngine() as engine:
            unknown = asyncio.create_task(_query(engine, flow, f"{UNKNOWN}{BOOK}", expected=44))
            try:
                await asyncio.wait_for(waiting.wait(), 2)
                await asyncio.wait_for(_query(engine, flow, f"{BUILTIN}{BOOK}"), 2)
                assert not unknown.done()
                release.set()
                await asyncio.wait_for(unknown, 2)
            finally:
                if not unknown.done():
                    unknown.cancel()
                    await asyncio.gather(unknown, return_exceptions=True)

    asyncio.run(run())
    site.no_application_identity(UNKNOWN)
    assert [identity for _, path, identity, _ in site.for_site(BUILTIN) if path == BOOK] == [None, SIGNED_IN]
    assert [identity for _, path, identity, _ in site.for_site(UNKNOWN) if path == BOOK] == [None]


def test_config_change_takes_effect_on_next_selection_even_on_a_cached_gateway(memory):
    site = memory()

    async def run():
        waiting, release = asyncio.Event(), asyncio.Event()

        async def pause_first_probe(origin):
            if origin == CONFIGURED and not waiting.is_set():
                waiting.set()
                await release.wait()

        async with api.KmdrEngine() as engine:
            lister = engine.get(api.DefaultLister)
            old_request = api.ListRequest(f"{CONFIGURED}{BOOK}")
            authenticator = engine.get(api.DefaultAuthenticator)
            async with api.shared_auth(authenticator, _auth_request()) as auth:
                await auth()
                site.on_probe = pause_first_probe
                # 阻塞旧操作的匿名探测；新操作使用同一个已缓存的网关。
                previous = asyncio.create_task(lister.list(old_request, auth))
                try:
                    await asyncio.wait_for(waiting.wait(), 2)
                    await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(UNKNOWN))
                    with pytest.raises(api.BusinessError) as blocked:
                        await lister.list(old_request, auth)
                    assert blocked.value.code == 44 and not previous.done()
                    assert [identity for _, path, identity, _ in site.for_site(CONFIGURED) if path == BOOK] == [None]
                    release.set()
                    # 请求已开始不等于凭证已发出。探测期间撤权的旧来源也只能匿名访问。
                    with pytest.raises(api.BusinessError) as revoked:
                        await asyncio.wait_for(previous, 2)
                    assert revoked.value.code == 44
                    # 同一个先前陌生的来源收到明确配置后，下一次操作才授权。
                    await _query(engine, "bound", f"{UNKNOWN}{BOOK}")
                finally:
                    if not previous.done():
                        previous.cancel()
                        await asyncio.gather(previous, return_exceptions=True)

    asyncio.run(run())
    assert site.opens == {CONFIGURED: 1, UNKNOWN: 1}
    assert [identity for _, path, identity, _ in site.for_site(CONFIGURED) if path == BOOK] == [None, None]
    assert [identity for _, path, identity, _ in site.for_site(UNKNOWN) if path == BOOK] == [None, SIGNED_IN]
