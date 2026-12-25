"""用真实 aiohttp 回环流验证身份、状态成功与正文读取之间的取源时序。"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from aiohttp import ClientResponse, ClientSession, DummyCookieJar, TCPConnector, web

from examples.kmoe_offline import local_site
from kmdr.kmoe._account import parse_account
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import CommunicationError, ResponseParseError, SiteRejected

PROFILE = """
<script>var unrelated = 1;</script>
<script>var is_vip = 1; var user_level = 2;</script>
<table><tr id="div_nickname_display"><td>昵称</td><td>同名用户</td></tr></table>
<div id="div_user_nor">Lv2 每月額度 : 100 M 本月已用免費額度 : 10 M</div>
<div id="div_user_vip">VIP 額度 : 每月 5 日 VIP 每月額度 : 60 M 本月已經用VIP額度 : 2 M</div>
"""


def test_profile_only_reports_missing_applicable_quota():
    ordinary = '<div id="div_user_nor">Lv2 每月額度 : 100 M 本月已用免費額度 : 10 M</div>'
    plain = parse_account(ordinary, {})
    assert not plain.is_vip and plain.vip is None and plain.diagnostic is None
    assert parse_account(ordinary.replace("10 M", "未知"), {}).diagnostic == "PROFILE_QUOTA_INCOMPLETE"
    assert parse_account(PROFILE.replace("100 M", "未知").replace("60 M", "未知"), {}).diagnostic == "PROFILE_USER_TOTAL_MISSING"


def test_profile_and_two_sources_keep_intended_account():
    async def run():
        calls = []
        a_started, release_a = asyncio.Event(), asyncio.Event()

        async def profile(request):
            account = request.cookies.get("fixture", "")
            calls.append((request.path, account))
            if account == "expired":
                return web.Response(status=302, headers={"Location": "/login.php?prompt=1"})
            if account == "bad-page":
                return web.Response(text="<html>非资料页</html>")
            if account == "a":
                a_started.set()
                await release_a.wait()
            html = PROFILE if account == "a" else PROFILE.replace("60 M", "未知")
            response = web.Response(text=html)
            response.set_cookie("fixture", f"{account}-updated")
            return response

        async def refer(request):
            identity = request.cookies.get("fixture")
            calls.append((request.path, identity, dict(request.query)))
            return web.json_response({"code": 200, "url": f"/internal/{identity}.epub?token=fake"})

        app = web.Application()
        app.router.add_get("/my.php", profile)
        app.router.add_get("/getdownurl.php", refer)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            client = KmoeClient(session, site)
            a_cookie = {"fixture": "a", "other": "kept"}
            a_task = asyncio.create_task(client.account(cookies=a_cookie))
            try:
                await asyncio.wait_for(a_started.wait(), 2)
                b = await client.account(cookies={"fixture": "b"})
                b_source = await client.refer_source("book", "volume", cookies=b.cookies)
            finally:
                release_a.set()
                a = await a_task
            assert (a.level, a.nickname, a.is_vip) == (2, b.nickname, True)
            assert (a.ordinary.reset_day, a.ordinary.total, a.ordinary.used) == (1, 100, 10)
            assert (a.vip.reset_day, a.vip.total, a.vip.used) == (5, 60, 2)
            assert b.is_vip and b.vip is None and b.ordinary == a.ordinary
            assert a.diagnostic is None and b.diagnostic == "PROFILE_QUOTA_INCOMPLETE"
            assert a.cookies == {"fixture": "a-updated", "other": "kept"} and a_cookie["fixture"] == "a"
            with pytest.raises(SiteRejected) as expired:
                await client.account(cookies={"fixture": "expired"})
            assert expired.value.code == "COOKIE_EXPIRED"
            with pytest.raises(ResponseParseError) as malformed:
                await client.account(cookies={"fixture": "bad-page"})
            assert malformed.value.code == "PROFILE_RESPONSE_INVALID"

            a_source = await client.refer_source("book", "volume", cookies=a.cookies, book_format="mobi", vip=True)
            assert a_source.url == f"{site}/internal/a-updated.epub?token=fake" and b_source.url == f"{site}/internal/b-updated.epub?token=fake"
            assert a_source.headers == {"X-Km-From": "kb_http_down"} and b_source.cookies == {}
            direct_a = client.direct_source("book", "volume", cookies=a.cookies, book_format="MOBI", vip=True)
            direct_b = client.direct_source("book", "volume", cookies=b.cookies)
            assert direct_a.url == f"{site}/dl/book/volume/1/1/1/" and direct_b.url == f"{site}/dl/book/volume/1/2/0/"
            assert direct_a.cookies["fixture"] == "a-updated" and direct_b.cookies["fixture"] == "b-updated"
            assert "a-updated" not in repr((a, a_source, direct_a))
            assert not session.closed and calls == [
                ("/my.php", "a"),
                ("/my.php", "b"),
                ("/getdownurl.php", "b-updated", {"b": "book", "v": "volume", "mobi": "2", "vip": "0", "json": "1"}),
                ("/my.php", "expired"),
                ("/my.php", "bad-page"),
                ("/getdownurl.php", "a-updated", {"b": "book", "v": "volume", "mobi": "1", "vip": "1", "json": "1"}),
            ]

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["foreign-absolute", "foreign-relative-scheme", "same-absolute", "same-relative"])
def test_only_same_origin_login_redirect_expires_credentials(kind):
    async def run():
        events = []

        async def login(request):
            events.append((request.path, request.headers.get("Cookie")))
            return web.Response(text="不应跟随")

        foreign_app = web.Application()
        foreign_app.router.add_get("/login.php", login)
        async with local_site(foreign_app) as foreign:

            async def profile(request):
                events.append((request.path, request.headers.get("Cookie")))
                location = {
                    "foreign-absolute": f"{foreign}/login.php",
                    "foreign-relative-scheme": f"{foreign.removeprefix('http:')}/login.php",
                    "same-absolute": f"{request.scheme}://{request.host}/login.php",
                    "same-relative": "login.php?request=fixture",
                }[kind]
                return web.Response(status=302, headers={"Location": location})

            app = web.Application()
            app.router.add_get("/my.php", profile)
            app.router.add_get("/login.php", login)
            async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
                client = KmoeClient(session, site)
                if kind.startswith("foreign"):
                    with pytest.raises(CommunicationError) as redirect:
                        await client.account(cookies={"fixture": "a"})
                    assert redirect.value.status == 302
                else:
                    with pytest.raises(SiteRejected) as expired:
                        await client.account(cookies={"fixture": "a"})
                    assert expired.value.code == "COOKIE_EXPIRED"
                assert events == [("/my.php", "fixture=a")] and not session.closed

    asyncio.run(run())


@pytest.mark.parametrize(
    ("site", "location", "expires"),
    [
        ("https://mock.invalid", "https://MOCK.invalid:443/login.php", True),
        ("https://mock.invalid:443", "https://MOCK.invalid/login.php", True),
        ("http://mock.invalid", "//MOCK.invalid:80/login.php", True),
        ("http://mock.invalid:80", "//MOCK.invalid/login.php", True),
        ("https://mock.invalid", "https://mock.invalid:444/login.php", False),
        ("https://mock.invalid", "http://mock.invalid:443/login.php", False),
        ("https://mock.invalid", "https:///login.php", False),
        ("https://mock.invalid", "https://mock.invalid:/login.php", False),
    ],
)
def test_login_redirect_compares_effective_origin_before_normalization(site, location, expires):
    seen = []

    class Session:
        @asynccontextmanager
        async def request(self, method, url, **kwargs):
            seen.append((method, url.path, kwargs["allow_redirects"], kwargs["cookies"]))
            yield SimpleNamespace(status=302, headers={"Location": location})

    expected = SiteRejected if expires else CommunicationError
    with pytest.raises(expected) as outcome:
        asyncio.run(KmoeClient(Session(), site).account(cookies={"fixture": "a"}))
    if expires:
        assert outcome.value.code == "COOKIE_EXPIRED"
    else:
        assert outcome.value.status == 302
    assert seen == [("GET", "/my.php", False, {"fixture": "a"})]


@pytest.mark.parametrize(
    ("case", "error", "code"),
    [
        ("http-status", CommunicationError, None),
        ("quota", SiteRejected, "QUOTA_EXCEEDED"),
        ("other-refusal", SiteRejected, "REFER_REJECTED"),
        ("bad-json", ResponseParseError, "REFER_JSON_INVALID"),
        ("missing-code", ResponseParseError, "REFER_CODE_INVALID"),
        ("bad-source", ResponseParseError, "REFER_URL_INVALID"),
    ],
)
def test_refer_checks_http_status_then_notifies_then_reads(monkeypatch, case, error, code):
    async def run():
        events = []
        real_json = ClientResponse.json

        async def record_read(response, *args, **kwargs):
            events.append(("read", response.status))
            return await real_json(response, *args, **kwargs)

        async def refer(request):
            events.append(("request", request.method))
            if case == "http-status":
                return web.Response(status=503, text="不得读取")
            if case == "bad-json":
                return web.Response(text="<html>不是 JSON</html>")
            return web.json_response(
                {
                    "quota": {"code": 409, "msg": "達到下載額度限制"},
                    "other-refusal": {"code": 403, "msg": "虚构原文不得回显"},
                    "missing-code": [],
                    "bad-source": {"code": 200, "url": "https://fake:secret@fixture.invalid/file"},
                }[case]
            )

        def notify():
            events.append(("notify",))
            asyncio.get_running_loop().call_soon(events.append, ("next-loop",))

        monkeypatch.setattr(ClientResponse, "json", record_read)
        app = web.Application()
        app.router.add_get("/getdownurl.php", refer)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar(), raise_for_status=True) as session:
            with pytest.raises(error) as failure:
                await KmoeClient(session, site).refer_source("1", "2", cookies={"fixture": "a"}, on_response=notify)
            assert getattr(failure.value, "code", None) == code
            if case == "http-status":
                assert failure.value.status == 503 and events == [("request", "GET")]
            else:
                assert events[:3] == [("request", "GET"), ("notify",), ("read", 200)]
                assert events.count(("notify",)) == 1
            assert "secret" not in str(failure.value) and "不得回显" not in str(failure.value)
            assert not session.closed

    asyncio.run(run())


@pytest.mark.parametrize("cancel", [False, True], ids=["payload-truncated", "cancel-while-reading"])
def test_refer_incomplete_http_body_keeps_confirmation(monkeypatch, cancel):
    async def run():
        body_read_started, release_server = asyncio.Event(), asyncio.Event()
        events = []
        real_json = ClientResponse.json

        async def record_read(response, *args, **kwargs):
            if response.url.path == "/getdownurl.php":
                events.append(("read", response.status))
                body_read_started.set()
            return await real_json(response, *args, **kwargs)

        async def refer(request):
            events.append(("request",))
            response = web.StreamResponse(headers={"Content-Length": "128", "Content-Type": "application/json"})
            await response.prepare(request)
            await response.write(b'{"code":')
            await release_server.wait()
            if not cancel:
                request.transport.close()
            return response

        async def health(request):
            return web.Response(text="usable")

        monkeypatch.setattr(ClientResponse, "json", record_read)
        app = web.Application()
        app.router.add_get("/getdownurl.php", refer)
        app.router.add_get("/health", health)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar(), connector=TCPConnector(limit=1)) as session:
            client = KmoeClient(session, site)
            pending = asyncio.create_task(client.refer_source("1", "2", cookies={}, on_response=lambda: events.append(("notify",))))
            try:
                await asyncio.wait_for(body_read_started.wait(), 2)
                assert not pending.done() and events == [("request",), ("notify",), ("read", 200)]
                if cancel:
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                else:
                    release_server.set()
                    with pytest.raises(CommunicationError) as failure:
                        await asyncio.wait_for(pending, 2)
                    assert failure.value.status is None and failure.value.__cause__ is not None
                async with session.get(f"{site}/health") as response:
                    assert await response.text() == "usable"
                assert events == [("request",), ("notify",), ("read", 200)]
            finally:
                release_server.set()
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

    asyncio.run(run())


def test_refer_disconnect_before_headers_is_not_replayed():
    async def run():
        events = []

        async def refer(request):
            events.append("request")
            request.transport.close()
            return web.Response()

        app = web.Application()
        app.router.add_get("/getdownurl.php", refer)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            with pytest.raises(CommunicationError) as failure:
                await KmoeClient(session, site).refer_source("1", "2", cookies={}, on_response=lambda: events.append("notify"))
            assert failure.value.__cause__ is not None and events == ["request"] and not session.closed

    asyncio.run(run())


def test_refer_guard_bypasses_session_middleware_only_for_its_own_requests():
    async def run():
        seen = []
        middleware_calls = []

        async def middleware(request, send):
            middleware_calls.append(request.url.path)
            request.headers["X-Fixture-Middleware"] = "applied"
            return await send(request)

        async def handler(request):
            seen.append((request.path, request.headers.get("X-Fixture-Middleware"), request.headers.get("X-Fixture-Session")))
            if request.path == "/getdownurl.php":
                if request.query["v"] == "disconnected":
                    request.transport.close()
                    return web.Response()
                return web.json_response({"code": 200, "url": "/fixture-file.epub"})
            return web.Response(text=PROFILE)

        app = web.Application()
        app.router.add_get("/my.php", handler)
        app.router.add_get("/getdownurl.php", handler)
        async with (
            local_site(app) as site,
            ClientSession(
                cookie_jar=DummyCookieJar(),
                middlewares=(middleware,),
                headers={"X-Fixture-Session": "original"},
            ) as session,
        ):
            notify = []
            client = KmoeClient(session, site)
            await client.account(cookies={})
            assert (await client.refer_source("1", "2", cookies={}, on_response=lambda: notify.append("ok"))).url == f"{site}/fixture-file.epub"
            with pytest.raises(CommunicationError):
                await client.refer_source("1", "disconnected", cookies={}, on_response=lambda: notify.append("not-ok"))
            async with session.get(f"{site}/my.php") as response:
                assert response.status == 200
            assert middleware_calls == ["/my.php", "/my.php"] and notify == ["ok"]
            assert seen == [
                ("/my.php", "applied", "original"),
                ("/getdownurl.php", None, "original"),
                ("/getdownurl.php", None, "original"),
                ("/my.php", "applied", "original"),
            ]
            assert dict(session.headers) == {"X-Fixture-Session": "original"} and not session.closed

    asyncio.run(run())
