"""用真实 KmoeClient 和隔离回环测试网关，不下文件或关闭借用会话。"""

import asyncio
from types import MappingProxyType, SimpleNamespace

import pytest
from aiohttp import ClientResponse, ClientSession, DummyCookieJar, TCPConnector, web

from examples.kmoe_offline import local_site
from kmdr.engine._site.gateway import open_gateway
from kmdr.engine.errors import BusinessError
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.models import BookInfo, VolInfo


def test_detail_requests_use_only_this_gateway_call_identity():
    async def run():
        calls = []

        async def detail(request):
            calls.append((request.path, request.cookies.get("fixture")))
            response = web.Response(
                text='<font class="text_bglight_big">示例</font><input name="bookid" value="1"><script>Kmoe.book("hash")</script>'
            )
            response.set_cookie("fixture", "visit-only")
            return response

        async def volumes(request):
            calls.append((request.path, request.cookies.get("fixture"), request.query["h"]))
            return web.json_response({"voldata": [["2", "0", "0", "單行本", "1", "示例卷", "1", "", "", "", "", "1"]]})

        app = web.Application()
        app.router.add_get("/c/1.htm", detail)
        app.router.add_get("/data_book.php", volumes)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            gateway = await open_gateway(KmoeClient(session, site), request_slots=asyncio.Semaphore(1))
            known = BookInfo("1", "原名", "/m/c/1.htm?from=search#volumes", "原作者", "", "")
            for cookies in (None, {}, {"fixture": "account-a"}, {"fixture": "account-b"}, None):
                credential = None if cookies is None else SimpleNamespace(cookies=MappingProxyType(cookies))
                details = await gateway.book_details_for(known.url, known_book=known, credential=credential)
                assert type(details.book) is BookInfo and details.book.url == known.url and details.book.author == "原作者"
                assert type(details.volumes[0]) is VolInfo and details.volumes[0].id == "2"
            await gateway.aclose()
            assert not session.closed
        assert calls == [
            ("/c/1.htm", None),
            ("/data_book.php", "visit-only", "hash"),
            ("/c/1.htm", None),
            ("/data_book.php", None, "hash"),
            ("/c/1.htm", "account-a"),
            ("/data_book.php", "account-a", "hash"),
            ("/c/1.htm", "account-b"),
            ("/data_book.php", "account-b", "hash"),
            ("/c/1.htm", None),
            ("/data_book.php", "visit-only", "hash"),
        ]

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["ok", "status-failure", "rejected", "body-error", "cancel-body", "no-headers"])
def test_refer_real_protocol_notifies_before_body_and_never_replays(mode, monkeypatch):
    async def run():
        events = []
        read_started, release_server = asyncio.Event(), asyncio.Event()
        real_json = ClientResponse.json

        async def json(response, *args, **kwargs):
            events.append(("read", response.status))
            read_started.set()
            return await real_json(response, *args, **kwargs)

        async def refer(request):
            events.append(("request", request.cookies.get("fixture")))
            if mode == "status-failure":
                return web.Response(status=503, text="不得读取")
            if mode == "no-headers":
                request.transport.close()
                return web.Response()
            if mode == "rejected":
                return web.json_response({"code": 409, "msg": "達到下載額度限制"})
            if mode in {"body-error", "cancel-body"}:
                response = web.StreamResponse(headers={"Content-Length": "128", "Content-Type": "application/json"})
                await response.prepare(request)
                await response.write(b'{"code":')
                await release_server.wait()
                if mode == "body-error":
                    request.transport.close()
                return response
            return web.json_response({"code": 200, "url": "/fixture.epub?token=fiction"})

        async def health(request):
            return web.Response(text="会话仍可使用")

        monkeypatch.setattr(ClientResponse, "json", json)
        app = web.Application()
        app.router.add_get("/getdownurl.php", refer)
        app.router.add_get("/health", health)
        slots = asyncio.Semaphore(1)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar(), connector=TCPConnector(limit=1)) as session:
            gateway = await open_gateway(KmoeClient(session, site), request_slots=slots)

            def confirm():
                assert slots.locked()
                events.append(("confirmed",))
                asyncio.get_running_loop().call_soon(events.append, ("next-loop",))

            credential = SimpleNamespace(cookies=MappingProxyType({"fixture": "account-a"}))
            pending = asyncio.create_task(gateway.refer_source_for("1", "2", credential=credential, on_response=confirm))
            try:
                if mode == "ok":
                    source = await pending
                    assert source.url == f"{site}/fixture.epub?token=fiction" and source.headers == {"X-Km-From": "kb_http_down"}
                elif mode == "cancel-body":
                    await asyncio.wait_for(read_started.wait(), 2)
                    assert not pending.done()
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                else:
                    if mode == "body-error":
                        await asyncio.wait_for(read_started.wait(), 2)
                        release_server.set()
                    with pytest.raises(BusinessError) as failure:
                        await asyncio.wait_for(pending, 2)
                    assert failure.value.code == (22 if mode == "rejected" else 51)
                    assert failure.value.__cause__ is None and failure.value.__context__ is None

                if mode in {"status-failure", "no-headers"}:
                    assert events == [("request", "account-a")]
                else:
                    assert events[:3] == [("request", "account-a"), ("confirmed",), ("read", 200)]
                    assert events.count(("request", "account-a")) == events.count(("confirmed",)) == 1
                direct = gateway.direct_source_for("1", "2", credential=credential)
                assert direct.url == f"{site}/dl/1/2/1/2/0/" and direct.cookies == credential.cookies
                assert not slots.locked()
                await gateway.aclose()
                async with session.get(f"{site}/health") as response:
                    assert await response.text() == "会话仍可使用"
            finally:
                release_server.set()
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

    asyncio.run(run())
