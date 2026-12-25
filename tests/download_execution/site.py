"""只监听回环地址；通过明确保存镜像授信，不替换协议或来源检查。"""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import NamedTuple, Optional

from aiohttp import web
from aiohttp.test_utils import TestServer

from kmdr import engine as api
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

BOOK = BookInfo("123", "书:样本/A", "/c/123.htm", "测试", "完结", "今天")
BODY = b"abcdefgh"


def volume(index=1, size=2):
    return VolInfo(f"{index:02}", "", False, VolumeType.VOLUME, index, f"卷?{index}", 5, size)


class Call(NamedTuple):
    kind: str
    account: Optional[str]
    volume: Optional[str]
    span: Optional[str]


class Site:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.active = self.peak = 0

    async def serve(self, request):
        if request.path == "/login.php":
            assert request.method == "HEAD" and not request.cookies
            return web.Response()
        account = request.cookies.get("sid")
        span = request.headers.get("Range")
        if request.path == "/getdownurl.php":
            call = Call("refer", account, request.query["v"], span)
        elif request.path == "/my.php":
            call = Call("account", account, None, None)
        elif request.path.startswith("/dl/"):
            call = Call("direct", account, request.path.split("/")[3], span)
        else:
            call = Call("file", account, request.path.split("/")[-1], span)
        self.calls.append(call)
        file_request = call.kind in ("direct", "file")
        if file_request:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            if self.handler is not None:
                result = await self.handler(request, call)
                if result is not None:
                    return result
            if call.kind == "refer":
                return web.json_response({"code": 200, "url": f"/file/{call.volume}?token=private-link"})
            if call.kind == "account":
                return web.Response(text='<div id="div_user_nor">Lv1每月額度: 100M 本月已用免費額度: 0M</div>')
            if span:
                start, end = span.removeprefix("bytes=").split("-")
                start, end = int(start), int(end) if end else len(BODY) - 1
                return web.Response(status=206, body=BODY[start : end + 1], headers={"Content-Range": f"bytes {start}-{end}/{len(BODY)}"})
            return web.Response(body=BODY)
        finally:
            if file_request:
                self.active -= 1


@asynccontextmanager
async def running(handler=None, *, workers=2):
    site = Site(handler)
    app = web.Application()
    app.router.add_get("/{path:.*}", site.serve)
    async with TestServer(app, host="127.0.0.1") as server, api.KmdrEngine(num_workers=workers) as engine:
        configured = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(str(server.make_url("/"))))
        assert not configured.warnings
        auth = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
        yield engine, auth.account, site


async def plan(downloader, account, *volumes, **options):
    return await downloader.plan(account, api.BookDetails(BOOK, volumes or (volume(),)), api.VolumeSelection(), api.DownloadOptions(**options))


def file_for(plan, index=1):
    return Path(plan.view.target_path) / f"[Kmoe][书：样本／A][卷？{index}].epub"
