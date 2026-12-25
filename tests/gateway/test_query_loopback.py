"""不经旧入口，使用真实 EngineContext、网关和回环协议验证 5.7 的查询部分。"""

import asyncio
import json

from aiohttp import web

from examples.kmoe_offline import local_site
from kmdr import engine as api
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.engine._site.queries import DefaultAuthenticator, DefaultCataloger, DefaultLister


def test_public_query_calls_with_real_gateway_and_loopback(tmp_path, monkeypatch):
    async def run():
        requests = []

        async def response(request):
            path = request.path
            identity = request.cookies.get("fixture")
            requests.append((request.method, path, identity))
            if path == "/login.php":
                return web.Response()
            if path == "/login_act.php":
                form = await request.post()
                assert form["email"] == "fixture" and form["passwd"] == "fiction"
                payload = web.json_response({"msgid": "m100"})
                payload.set_cookie("fixture", "issued")
                return payload
            if path == "/my.php":
                assert identity == "issued"
                payload = web.Response(text='<script>var user_level=2;</script><div id="div_user_nor"></div>')
                payload.set_cookie("fixture", "renewed")
                return payload
            if path.startswith("/l/"):
                assert identity == "renewed"
                args = ("/m/c/b1.htm?from=search#volumes", "", "", "x", "x", "x", "x", "", "示例", "画家", "", "")
                row = f"disp_divinfo(el, {', '.join(json.dumps(value, ensure_ascii=False) for value in args)});"
                return web.Response(text=f'<script>disp_divpage("page", "fixture", "1");{row}</script>')
            if path == "/c/b1.htm":
                if identity is None:
                    return web.Response(text='<font class="text_bglight_big">為符合要求，此書內容已屏蔽</font>')
                assert identity == "renewed"
                return web.Response(
                    text='<font class="text_bglight_big">示例</font><input name="bookid" value="b1"><script>Kmoe.book("hash")</script>'
                )
            if path == "/data_book.php":
                assert identity == "renewed" and request.query == {"h": "hash"}
                return web.json_response({"voldata": [["v1", "0", "0", "單行本", "1", "示例卷", "1", "", "", "", "", "1"]]})
            raise AssertionError("不应发起文件传输或访问其他路由")

        app = web.Application()
        app.router.add_route("*", "/{route:.*}", response)
        async with local_site(app) as site:
            target = tmp_path / "fixture.json"
            target.write_text(json.dumps({"base_url": site}), encoding="ascii")
            monkeypatch.setattr(_exclusive, "_config_path", lambda: target)
            async with api.KmdrEngine() as engine:
                assert (await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(site))).changed
                authenticator = engine.get(DefaultAuthenticator)
                cataloger = engine.get(DefaultCataloger)
                lister = engine.get(DefaultLister)
                # 调用方只操作组件，不接触真实会话、账号存储、客户端或网关。
                async with api.shared_auth(authenticator, api.AuthRequest("fixture", "fiction", auto_save=False)) as auth:
                    catalog = await cataloger.catalog(api.CatalogRequest("fixture"), auth)
                    result = await lister.list(api.ListRequest(catalog.books[0].url, catalog.books[0]), auth)
                    assert (result.book.url, result.book.author) == (catalog.books[0].url, "画家")
                    assert result.volumes[0].id == "v1"
        assert requests.count(("POST", "/login_act.php", None)) == requests.count(("GET", "/my.php", "issued")) == 1
        assert [(path, identity) for _, path, identity in requests if path in {"/c/b1.htm", "/data_book.php"}] == [
            ("/c/b1.htm", None),
            ("/c/b1.htm", "renewed"),
            ("/data_book.php", "renewed"),
        ]

    asyncio.run(run())
