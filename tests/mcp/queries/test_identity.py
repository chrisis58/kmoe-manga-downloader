"""真实工具、账号刷新及受限引擎；只在协议客户端边界提供虚构站点。"""

import asyncio
import builtins
import getpass
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kmdr import engine as api
from kmdr.engine._site import gateway
from kmdr.frontend.mcp.protocol.contracts import ToolContext
from kmdr.frontend.mcp.tools.shared.identity import load_details
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import CommunicationError, SiteRejected
from kmdr.kmoe.models import BookInfo
from tests.mcp.support import call, connect, running

URL = "/c/A.htm"


@pytest.fixture
def station(service_args, monkeypatch):
    state = SimpleNamespace(profile=[], pages=[], error=None, requests=[])

    async def probe(*args, **kwargs):
        if state.error == "missing":
            pytest.fail("未登录不得先探测站点")
        return "https://kxx.moe"

    async def account(self, *, cookies):
        assert cookies == {"site": "offline-cookie"}
        state.profile.append(1)
        if state.error == "expired":
            raise SiteRejected("COOKIE_EXPIRED", "offline-cookie")
        if state.error == "network":
            raise CommunicationError("offline-cookie", status=503)
        return AccountProfile("测试", 1, False, RemoteAllowance(1, 10, 0), None, dict(cookies))

    async def details(self, url, *, cookies, **kwargs):
        state.pages.append(cookies is not None)
        if cookies is None:
            raise SiteRejected("BOOK_RESTRICTED", "offline-cookie")
        assert cookies == {"site": "offline-cookie"}
        return SimpleNamespace(book=BookInfo("A", "测试", url, "", "", ""), volumes=())

    authenticate = api.DefaultAuthenticator.authenticate

    async def observe(self, request):
        state.requests.append(request)
        return await authenticate(self, request)

    def unexpected(*args, **kwargs):
        pytest.fail("服务不得交互或重新登录")

    monkeypatch.setattr(api.DefaultAuthenticator, "authenticate", observe)
    monkeypatch.setattr(builtins, "input", unexpected)
    monkeypatch.setattr(getpass, "getpass", unexpected)
    monkeypatch.setattr(KmoeClient, "login", unexpected)
    monkeypatch.setattr(KmoeClient, "probe_mirror", probe)
    monkeypatch.setattr(KmoeClient, "account", account)
    monkeypatch.setattr(KmoeClient, "book_details", details)
    monkeypatch.setattr(gateway, "_QUERY_BACKOFF", ())
    return state


def _login():
    target = Path.home() / ".kmdr"
    saved = json.loads(target.read_bytes())
    saved.update(username="offline-user", cookie={"site": "offline-cookie"})
    target.write_text(json.dumps(saved), encoding="ascii")


@pytest.mark.parametrize(("mode", "expected"), [("missing", 21), ("expired", 21), ("network", 51), (None, None)])
def test_per_call_authentication(service_args, station, mode, expected):
    if mode != "missing":
        _login()
    station.error = mode

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            for key in ("username", "password", "cookies", "auth", "access_token"):
                denied = await call(client, "search_volumes", {"book_url": URL, key: "offline-cookie"}, error=41)
                assert "offline-cookie" not in str(denied)
            assert not station.requests
            result = await call(client, "search_volumes", {"book_url": URL}, error=expected)
            assert "offline-cookie" not in str(result) and "offline-user" not in str(result)
            assert station.requests == [api.AuthRequest()]
            if expected:
                error = result["error"]
                assert not station.pages
                if expected == 21:
                    assert all(step in error["hint"] for step in ("停止服务", "kmdr login", "重启"))
                    return
                assert not error["hint"] or "登录" not in error["hint"]
                station.error = None
            else:
                assert station.pages == [False, True]
            # 新调用重新验证；详情受限的二次请求不增加认证次数，瞬态错误不撤销登录。
            second = await call(client, "search_volumes", {"book_url": URL})
            assert second["data"]["total"] == 0
            assert len(station.profile) == 2 and len(station.requests) == 2 and station.requests[0] is not station.requests[1]

    asyncio.run(asyncio.wait_for(exercise(), 15))


def test_degradation_is_call_local(station, tmp_path):
    _login()
    station.error = "network"

    async def exercise():
        async with api.KmdrEngine(access_policy=api.AccessPolicy(str(tmp_path))) as engine:
            startup = await engine.get(api.RestrictedAccess).initialize()
            download, browse = ToolContext(engine, startup), ToolContext(engine, startup)
            identity, _ = await load_details(download, URL, for_download=True)
            assert identity.verification is api.Verification.DEGRADED and identity.view.available_mb is None
            assert download._warnings == [api.Notice.DEGRADED]
            with pytest.raises(api.BusinessError) as failure:
                await load_details(browse, URL)
            assert failure.value.code == 51 and not browse._warnings
            assert station.requests == [api.AuthRequest(for_download=True), api.AuthRequest()]

    asyncio.run(exercise())
