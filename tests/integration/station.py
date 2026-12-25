"""虚构站点。只响应本组用例需要的请求；登录、解析和传输都使用实际实现。"""

import asyncio
from contextlib import asynccontextmanager

from aiohttp import web

from examples.kmoe_offline import local_site

SEARCH = """<script>disp_divpage("div_page", "示例", "1", "1");
disp_divinfo(container, "/c/1.htm", "", "", "", "hide", "hide", "hide", "10", "示例", "作者", "更新中", "今天");</script>"""
BOOK = '<font class="text_bglight_big">示例</font><input name="bookid" value="1"><script>Kmoe.book("fixture")</script>'
ROWS = [[str(i), "0", "0", "單行本", str(i), f"卷{i}", "20", "", "", "", "", "8"] for i in (1, 2, 3)]


class Station:
    def __init__(self):
        self.forms = []
        self.calls = []
        self.invalid = set()
        self.balance = 100
        self.busy = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def handle(self, request):
        path = request.path
        user = request.cookies.get("fixture")
        self.calls.append((path, user))
        if path == "/login.php":
            assert not user and request.method == "HEAD"
            return web.Response()
        if path == "/login_act.php":
            form = await request.post()
            assert not user and form["passwd"] == "demo-input" and form["email"] in ("one", "two")
            self.forms.append(form["email"])
            response = web.json_response({"msgid": "m100"})
            response.set_cookie("fixture", form["email"])
            return response
        if path == "/my.php":
            assert user in ("one", "two")
            return web.Response(text=f'<div id="div_user_nor">Lv1每月額度: {self.balance}M 本月已用免費額度: 0M</div>')
        if path.startswith("/l/"):
            assert user == "one"
            return web.Response(text=SEARCH)
        if path == "/c/1.htm":
            assert not user
            return web.Response(text=BOOK)
        if path == "/data_book.php":
            assert not user
            return web.json_response({"voldata": ROWS})
        if path == "/getdownurl.php" or path.startswith("/dl/"):
            assert user in ("one", "two")
            if user in self.invalid:
                return web.Response(status=302, headers={"Location": "/login.php"})
            if path == "/getdownurl.php":
                return web.json_response({"code": 200, "url": "/content"})
        else:
            assert path == "/content" and not user
        self.busy.set()
        await self.release.wait()
        return web.Response(body=b"fixture-content")


@asynccontextmanager
async def station():
    mock = Station()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", mock.handle)
    async with local_site(app) as site:
        try:
            yield site, mock
        finally:
            mock.release.set()
