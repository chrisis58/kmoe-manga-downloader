"""独立协议示例：python -m examples.kmoe_offline（只连接临时回环站点）。"""

import asyncio
from contextlib import asynccontextmanager

from aiohttp import ClientSession, DummyCookieJar, web

from kmdr.kmoe.client import KmoeClient


@asynccontextmanager
async def local_site(application):
    """在随机端口启动模拟站点，示例和离线用例都可使用。"""
    runner = web.AppRunner(application)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    finally:
        await runner.cleanup()


async def main():
    async def login_page(request):
        return web.Response(text="模拟登录页")

    async def login(request):
        form = await request.post()
        if form["email"] != "demo" or form["passwd"] != "fixture-password":
            return web.json_response({"msgid": "e400"})
        response = web.json_response({"msgid": "m100"})
        response.set_cookie("fixture", "demo")
        return response

    async def account(request):
        if request.cookies.get("fixture") != "demo":
            return web.Response(status=302, headers={"Location": "/login.php"})
        return web.Response(
            text="""
        <script>var user_level = 2;</script>
        <div id="div_user_nor">Lv2 每月額度 : 100 M 本月已用免費額度 : 10 M</div>
        """
        )

    async def book(request):
        return web.Response(text='<font class="text_bglight_big">示例书</font><input name="bookid" value="1"><script>Kmoe.book("fixture")</script>')

    async def volumes(request):
        return web.json_response({"voldata": [["v1", "0", "0", "單行本", "1", "第一卷", "1", "", "", "", "", "1"]]})

    async def refer(request):
        assert request.cookies.get("fixture") == "demo"
        assert request.query["b"] == "1" and request.query["v"] == "v1"
        return web.json_response({"code": 200, "url": "/fixture-file.epub"})

    app = web.Application()
    app.router.add_get("/login.php", login_page)
    app.router.add_post("/login_act.php", login)
    app.router.add_get("/my.php", account)
    app.router.add_get("/c/1.htm", book)
    app.router.add_get("/data_book.php", volumes)
    app.router.add_get("/getdownurl.php", refer)
    async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
        client = KmoeClient(session, site)
        assert await client.probe_mirror() == site
        cookies = await client.login("demo", "fixture-password")
        assert cookies == {"fixture": "demo"}
        profile = await client.account(cookies=cookies)
        assert profile.ordinary is not None and profile.ordinary.used == 10
        details = await client.book_details("/m/c/1.htm?from=search#volumes")
        book_id, volume_id = details.book.id, details.volumes[0].id
        confirmed = []
        source = await client.refer_source(book_id, volume_id, cookies=profile.cookies, on_response=lambda: confirmed.append(True))
        assert source.url == f"{site}/fixture-file.epub" and confirmed == [True]
        direct = client.direct_source(book_id, volume_id, cookies=profile.cookies)
        assert direct.url == f"{site}/dl/1/v1/1/2/0/" and direct.cookies == cookies
        # 此处只取得两类来源，不请求或保存文件。
        # 借用者用完后，创建会话的调用方仍然可以发起请求。
        async with session.get(f"{site}/login.php") as response:
            assert response.status == 200 and "Cookie" not in response.request_info.headers


if __name__ == "__main__":
    asyncio.run(main())
