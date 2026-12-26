"""受限模式只允许向已授权的目标取文件；跨源授权和用量确认相互独立。"""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from kmdr import engine as api
from kmdr.engine._transfer.request import FileRequest
from kmdr.kmoe.client import DownloadSource
from tests.offline_support import COOKIE, SITE, MockSite, mock_response

from .site import BODY, Site, file_for, plan

CDN = "https://cdn.kmdr.invalid"


def test_origin_checked_after_queueing_even_without_identity():
    async def run():
        site = MockSite({})
        checks = []
        slots = asyncio.Semaphore(0)

        def deny(origin):
            checks.append(origin)
            raise api.BusinessError(51)

        async def send():
            source = DownloadSource("https://CDN.KMDR.INVALID:443/entry?fixture=private-link", cookies=COOKIE)
            request = FileRequest(site, slots, source, credential_origin=SITE, before_request=deny)
            async with request.open():
                pytest.fail("未授权目标不应返回响应")

        pending = asyncio.create_task(send())
        await asyncio.sleep(0)
        assert not checks and not pending.done()
        slots.release()
        with pytest.raises(api.BusinessError) as error:
            await pending
        assert error.value.code == 51 and checks == [CDN] and not site.requests

    asyncio.run(run())


@asynccontextmanager
async def _running(tmp_path, handler):
    site = Site(handler)
    app = web.Application()
    app.router.add_get("/{path:.*}", site.serve)
    async with TestServer(app, host="127.0.0.1") as server:
        origin = str(server.make_url("/").origin())
        async with api.KmdrEngine() as setup:
            configured = await setup.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(origin))
            assert not configured.warnings
        policy = api.AccessPolicy(start_dir=str(tmp_path), file_origins=(CDN,))
        async with api.KmdrEngine(num_workers=1, access_policy=policy) as engine:
            await engine.get(api.RestrictedAccess).initialize()
            auth = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            yield engine, auth.account, site, origin


@pytest.mark.parametrize("changed", ["http://cdn.kmdr.invalid:443", f"{CDN}:8443", f"{CDN}.other.invalid"])
def test_file_grant_matches_only_the_exact_origin(changed, account_file, tmp_path):
    account_file()

    async def run():
        async with _running(tmp_path, None) as (engine, _, _, origin):
            redirect = mock_response(headers={"Location": f"{changed}/unexpected"})
            redirect.status = 302
            cdn = MockSite({f"{CDN}/first": redirect})
            source = DownloadSource(f"{CDN}/first", {"Authorization": "fixture", "Cookie": "fixture"}, COOKIE)
            request = FileRequest(cdn, asyncio.Semaphore(1), source, credential_origin=origin, before_request=engine._context.check_file_origin)
            with pytest.raises(api.BusinessError) as denied:
                async with request.open():
                    pytest.fail("不应跟随到授权范围外的目标")
            assert denied.value.code == 51 and denied.value.diagnostic == "FILE_ORIGIN_DENIED"
            assert changed not in repr(denied.value.info)
            # 即便文件来源获准，向该来源发起站点请求仍按普通站点授权规则拒绝。
            with pytest.raises(api.BusinessError) as site_error:
                engine._context.check_site(CDN)
            assert site_error.value.code == 51 and site_error.value.diagnostic is None
            (first,) = cdn.requests
            assert first[1]["cookies"] is None and first[1]["headers"] == {"Accept-Encoding": "identity"}

    asyncio.run(run())


@pytest.mark.parametrize("kind", [api.DirectDownloader, api.ReferViaDownloader, api.FailoverDirectDownloader, api.FailoverReferViaDownloader])
def test_allowed_cdn_and_return_hop_stay_anonymous(kind, account_file, tmp_path, monkeypatch):
    account_file()

    async def source(request, call):
        if call.kind == "refer":
            return web.json_response({"code": 200, "url": f"{CDN}/file?token=private-link"})
        if call.kind == "direct":
            return web.Response(status=302, headers={"Location": f"{CDN}/file?token=private-link"})

    async def run():
        async with _running(tmp_path, source) as (engine, account, site, origin):
            # 仅在会话发送边界用内存 HTTPS 替身；站点、取源与返回原站的一跳都走真实回环。
            first = mock_response(headers={"Location": "//CDN.KMDR.INVALID:443/next"})
            second = mock_response(headers={"Location": f"{origin}/file/01"})
            first.status, second.status = 307, 308
            cdn = MockSite({f"{CDN}/file?token=private-link": first, f"{CDN}/next": second})
            get = ClientSession.get

            def route(session, url, **kwargs):
                if str(url.origin()) == CDN:
                    return cdn.get(url, **kwargs)
                return get(session, url, **kwargs)

            monkeypatch.setattr(ClientSession, "get", route)
            downloader = engine.get(kind)
            preview = await plan(downloader, account, try_multi_part=True)
            result = await downloader.wait((await downloader.submit(preview)).batch_id)
            assert result.summary.completed == 1 and file_for(preview).read_bytes() == BODY
            assert "private-link" not in repr(result)
            assert [kw["headers"]["Range"] for _, kw in cdn.requests] == ["bytes=0-0"] * 2 + ["bytes=0-7"] * 2
            for _, options in cdn.requests:
                assert not options["cookies"] and not options["allow_redirects"]
                assert set(options["headers"]) <= {"Range", "Accept-Encoding", "X-Km-From"}
            assert [c.account for c in site.calls if c.kind == "file"] == [None, None]
            assert all(c.account == "alpha" for c in site.calls if c.kind != "file")

    asyncio.run(run())


@pytest.mark.parametrize("kind", [api.FailoverDirectDownloader, api.FailoverReferViaDownloader])
def test_disconnected_get_rechecks_mirror_before_aiohttp_replay(kind, tmp_path, account_file):
    config = account_file()

    async def run():
        attempts = []

        async def source(request, call):
            if call.kind == "refer":
                return None
            attempts.append(call)
            if len(attempts) == 1:
                # GET 已到达，尚未发送响应。此时撤销镜像授权，触发 aiohttp 的连接重试。
                changed = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(SITE))
                assert changed.changed and not changed.warnings
                request.transport.close()
            return web.Response(body=BODY)

        async with _running(tmp_path, source) as (engine, account, _, _):
            downloader = engine.get(kind)
            preview = await plan(downloader, account, retry=0, disable_multi_part=True)
            result = await downloader.wait((await downloader.submit(preview)).batch_id)
            assert len(attempts) == 1 and result.first_failure.code == 51
            assert not file_for(preview).exists()
        member = json.loads(config.read_bytes())["cred_pool"][0]
        assert member["user_quota"].get("unsynced_usage", 0) == (2 if kind is api.FailoverReferViaDownloader else 0)

    asyncio.run(run())


@pytest.mark.parametrize("method", ["direct", "refer"])
@pytest.mark.parametrize("stage", ["probe", "part", "fallback", "retry", "probe-retry", "part-retry", "hop", "switch"])
def test_denied_origin_never_reached_or_replayed(method, stage, account_file, tmp_path, monkeypatch):
    config = account_file(2)
    sleep = asyncio.sleep

    async def no_backoff(delay, *args, **kwargs):
        await sleep(0 if delay in (1, 2, 3) else delay, *args, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", no_backoff)

    async def run():
        received, spans = [], []

        async def forbidden(request):
            received.append(request.path)
            return web.Response(body=BODY)

        async def source(request, call):
            if stage == "switch" and call.account == "alpha":
                return web.Response(status=302, headers={"Location": "/login.php"})
            if call.kind == "refer":
                if stage in ("probe", "switch"):
                    return web.json_response({"code": 200, "url": blocked})
                return None  # 先返回合法同源文件入口。
            spans.append(call.span)
            if stage in ("part", "part-retry") and call.span == "bytes=0-0":
                return None  # 确认后才在实际分片遇到拒绝。
            if stage == "fallback" and call.span == "bytes=0-0":
                return web.Response(body=BODY)
            if stage.endswith("retry") and len(spans) == (2 if stage == "part-retry" else 1):
                return web.Response(status=503)
            if stage == "hop" and len(spans) == 1:
                return web.Response(status=307, headers={"Location": "/next"})
            return web.Response(status=302, headers={"Location": blocked.removeprefix("http:")})

        app = web.Application()
        app.router.add_get("/{path:.*}", forbidden)
        async with TestServer(app, host="127.0.0.1") as other, _running(tmp_path, source) as (engine, account, site, origin):
            blocked = str(other.make_url("/file?token=private-link"))
            checks = []
            check = engine._context.check_file_origin

            def record(value):
                checks.append(value)
                check(value)

            monkeypatch.setattr(engine._context, "check_file_origin", record)
            downloader = engine.get(api.FailoverDirectDownloader if method == "direct" else api.FailoverReferViaDownloader)
            multipart = stage in ("probe", "part", "fallback", "probe-retry", "part-retry")
            preview = await plan(downloader, account, retry=1, try_multi_part=multipart, disable_multi_part=not multipart)
            result = await downloader.wait((await downloader.submit(preview)).batch_id)
            assert result.summary.failed == 1 and result.first_failure.code == 51
            assert result.first_failure.diagnostic == "FILE_ORIGIN_DENIED"
            assert str(other.make_url("/").origin()) not in repr(result.first_failure)
            assert "private-link" not in repr(result) and not file_for(preview).exists() and not received
            expected = {
                "probe": [] if method == "refer" else ["bytes=0-0"],
                "part": ["bytes=0-0", "bytes=0-7"],
                "fallback": ["bytes=0-0", None],
                "retry": [None, None],
                "probe-retry": ["bytes=0-0", "bytes=0-0"],
                "part-retry": ["bytes=0-0", "bytes=0-7", "bytes=0-7"],
                "hop": [None, None],
                "switch": [] if method == "refer" else [None],
            }
            assert spans == expected[stage]
            sent = [call for call in site.calls if call.kind != "refer"]
            assert checks == [origin] * len(sent) + [str(other.make_url("/").origin())]
            if method == "refer" or stage == "switch":
                assert [c.account for c in site.calls if c.kind == method] == (["alpha", "beta"] if stage == "switch" else ["alpha"])
            assert not (await engine._context.pool())._reservations

        members = json.loads(config.read_bytes())["cred_pool"]
        charged = 2 if method == "refer" or stage in ("part", "part-retry", "fallback") else 0
        assert [m["user_quota"].get("unsynced_usage", 0) for m in members] == ([0, charged] if stage == "switch" else [charged, 0])

    asyncio.run(run())
