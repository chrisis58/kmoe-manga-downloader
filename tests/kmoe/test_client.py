"""独立会话、镜像及登录调用的回环验证。"""

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import ClientHttpProxyError, ClientResponseError, ClientSession, DummyCookieJar, web

from examples.kmoe_offline import local_site
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import CommunicationError, ResponseParseError, SiteRejected


@pytest.mark.parametrize(
    ("kind", "status", "expected"),
    [
        (ClientHttpProxyError, 403, 403),
        (ClientHttpProxyError, 407, 407),
        (ClientHttpProxyError, 503, 503),
        (ClientHttpProxyError, 0, None),
        (ClientResponseError, 429, 429),
        (ClientResponseError, 600, None),
    ],
)
def test_session_http_exception_preserves_only_valid_status(kind, status, expected):
    failure = kind(
        SimpleNamespace(real_url="http://fixture.invalid/?name=fake-url"),
        (),
        status=status,
        message="fake-message",
        headers={"Proxy-Authorization": "fake-header"},
    )
    calls = []

    def request(method, url, **options):
        calls.append((method, url.path))
        raise failure

    async def run():
        client = KmoeClient(SimpleNamespace(request=request), "https://fixture.invalid")
        with pytest.raises(CommunicationError) as caught:
            await client.account(cookies={"fixture": "fake-cookie"})
        error = caught.value
        assert (error.status, error.__cause__) == (expected, failure)
        assert vars(error) == {"status": expected} and "fake-" not in repr(error)

    asyncio.run(run())
    assert calls == [("GET", "/my.php")]


@pytest.mark.parametrize("relative_scheme", [False, True])
def test_mirror_order_skips_redirect_and_deduplicates(relative_scheme):
    async def run():
        seen = []

        def mirror(label, status):
            async def handler(request):
                seen.append((label, request.method, request.path, request.headers.get("Cookie")))
                return web.Response(status=status, headers={"Location": "/must-not-follow"} if status == 302 else {})

            app = web.Application()
            app.router.add_head("/login.php", handler)
            return app

        async with (
            local_site(mirror("book", 302)) as primary,
            local_site(mirror("configured", 503)) as configured,
            local_site(mirror("fallback", 200)) as fallback,
            ClientSession(cookie_jar=DummyCookieJar(), raise_for_status=True) as session,
        ):
            client = KmoeClient(session, configured)
            book_base = primary.removeprefix("http:") if relative_scheme else primary
            assert await client.probe_mirror(configured, fallback, book_url=f"{book_base}/c/1.htm") == fallback
            assert seen == [(label, "HEAD", "/login.php", None) for label in ("book", "configured", "fallback")]
            with pytest.raises(CommunicationError) as failure:
                await client.probe_mirror(primary, book_url="/c/1.htm")
            assert failure.value.__cause__.status == 302
            assert [call[0] for call in seen] == ["book", "configured", "fallback", "configured", "book"]
            assert not session.closed

    asyncio.run(run())


@pytest.mark.parametrize(
    ("case", "error", "code"),
    [
        ("invalid-password", SiteRejected, "e400"),
        ("non-json", ResponseParseError, "LOGIN_JSON_INVALID"),
        ("not-an-object", ResponseParseError, "LOGIN_CODE_INVALID"),
        ("missing-cookie", ResponseParseError, "LOGIN_COOKIES_MISSING"),
        ("http-failure", CommunicationError, None),
    ],
)
def test_login_response_categories(case, error, code):
    async def run():
        seen = []

        async def login(request):
            seen.append((request.headers.get("Referer"), dict(await request.post())))
            if case == "non-json":
                return web.Response(text="not JSON")
            if case == "http-failure":
                return web.Response(status=503)
            return web.json_response({"invalid-password": {"msgid": "e400"}, "missing-cookie": {"msgid": "m100"}, "not-an-object": []}[case])

        app = web.Application()
        app.router.add_post("/login_act.php", login)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            with pytest.raises(error) as failure:
                await KmoeClient(session, site).login("fixture", "fiction")
            assert getattr(failure.value, "code", None) == code
            if case == "http-failure":
                assert failure.value.status == 503
            assert seen == [("/login.php", {"email": "fixture", "passwd": "fiction", "keepalive": "on"})]
            assert not session.closed

    asyncio.run(run())


def test_login_cancellation_does_not_close_session():
    async def run():
        started, release = asyncio.Event(), asyncio.Event()

        async def login(request):
            started.set()
            await release.wait()
            return web.Response()

        async def health(request):
            return web.Response(text="usable")

        app = web.Application()
        app.router.add_post("/login_act.php", login)
        app.router.add_get("/health", health)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            pending = asyncio.create_task(KmoeClient(session, site).login("fixture", "fiction"))
            try:
                await asyncio.wait_for(started.wait(), 2)
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
                async with session.get(f"{site}/health") as response:
                    assert await response.text() == "usable"
            finally:
                release.set()
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

    asyncio.run(run())
