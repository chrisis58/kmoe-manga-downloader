"""逐个请求验证真实目标、来源和本机令牌；拒绝不得到达 SDK。"""

import asyncio

import pytest

from kmdr.engine import BusinessError, KmdrEngine, ServiceCredentials, ServiceToken
from kmdr.frontend.mcp.http.security import HttpPolicy
from kmdr.frontend.mcp.local.cli import argument_parser
from tests.mcp.support import running

_TOKEN = ServiceToken("A" * 43)
_AUTH = (b"Authorization", b"Bearer " + _TOKEN.value.encode("ascii"))
_HOST = (b"Host", b"127.0.0.1:8000")
_ORIGIN = (b"Origin", b"http://127.0.0.1:8000")


def _policy(*options):
    return HttpPolicy(argument_parser().parse_args(["serve", *options]))


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--host", "https://mcp.example.org"),
        ("--host", "localhost:8000"),
        ("--host", "127.1"),
        ("--host", "0x7f000001"),
        ("--host", "::1%local"),
        ("--allow-host", "*"),
        ("--allow-host", "[::]:8000"),
        ("--allow-host", "mcp.example.org:*"),
        ("--allow-host", "mcp.example.org:080"),
        ("--allow-host", "localhost:65536"),
        ("--allow-host", "https://mcp.example.org"),
        ("--allow-host", "[127.0.0.1]"),
        ("--allow-origin", "https://*.example.org"),
        ("--allow-origin", "https://fixture-secret@mcp.example.org"),
        ("--allow-origin", "https://mcp.example.org/"),
        ("--allow-origin", "https://mcp.example.org?"),
        ("--allow-origin", "https://mcp.example.org#"),
        ("--allow-origin", "https://mcp.example.org:0"),
        ("--allow-origin", "https://mcp.example.org\n"),
        ("--allow-origin", "file://localhost"),
    ],
)
def test_invalid_settings_do_not_echo_input(option, value):
    with pytest.raises(BusinessError) as caught:
        _policy(option, value)
    assert caught.value.code == 41 and caught.value.__context__ is None
    assert "fixture-secret" not in repr(caught.value.info)


@pytest.mark.parametrize(
    ("name", "value"), [("port", True), ("port", 0), ("port", 65536), ("host", None), ("allow_host", "abc"), ("allow_origin", [None])]
)
def test_policy_rechecks_namespace(name, value):
    args = argument_parser().parse_args(["serve"])
    setattr(args, name, value)
    with pytest.raises(BusinessError) as caught:
        HttpPolicy(args)
    assert caught.value.code == 41


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ([_HOST, _AUTH], 200),
        ([_HOST, _ORIGIN, _AUTH], 200),
        ([_AUTH], 421),
        ([_HOST, (b"host", _HOST[1]), _AUTH], 421),
        ([(b"host", b"127.0.0.1"), _AUTH], 421),
        ([(b"host", b"127.0.0.1:8000,"), _AUTH], 421),
        ([(b"host", b"127.0.0.1:8000\xff"), _AUTH], 421),
        ([_HOST, _ORIGIN, (b"origin", _ORIGIN[1]), _AUTH], 403),
        ([_HOST, (b"origin", b""), _AUTH], 403),
        ([_HOST, (b"origin", b"null"), _AUTH], 403),
        ([_HOST, (b"origin", b"https://127.0.0.1:8000"), _AUTH], 403),
        ([_HOST, (b"origin", b"http://127.0.0.1:8000/"), _AUTH], 403),
        ([_HOST, (b"origin", _ORIGIN[1] + b" " + _ORIGIN[1]), _AUTH], 403),
        ([_HOST, (b"origin", b"\xff"), _AUTH], 403),
        ([_HOST, _ORIGIN], 401),
        ([_HOST, _AUTH, (b"authorization", _AUTH[1])], 401),
        ([_HOST, (b"authorization", _AUTH[1] + b", " + _AUTH[1])], 401),
        ([_HOST, (b"authorization", b"Bearer  " + b"A" * 43)], 401),
        ([_HOST, (b"authorization", b"Basic " + b"A" * 43)], 401),
        ([_HOST, (b"authorization", b"bEaReR " + b"A" * 43)], 200),
        ([_HOST, (b"authorization", b"Bearer \xff")], 401),
    ],
)
def test_original_headers(headers, status):
    assert _policy().authorize({"headers": headers}, _TOKEN) == status


@pytest.mark.parametrize(("bind", "local"), [("0.0.0.0", "127.0.0.1"), ("::", "[::1]")])
def test_wildcard_listener_does_not_grant_wildcard_access(bind, local):
    policy = _policy("--host", bind, "--port", "80", "--allow-host", "MCP.example.org:443", "--allow-origin", "https://web.example.org")

    def authorize(host, origin):
        return policy.authorize({"headers": [(b"host", host.encode()), (b"origin", origin.encode()), _AUTH]}, _TOKEN)

    assert authorize(local, f"http://{local}:80") == 200
    assert authorize("other.example.org", f"http://{local}") == 421
    assert authorize("mcp.example.org", "https://web.example.org") == 421
    assert authorize("mcp.example.org:443", "https://mcp.example.org") == 403
    assert authorize("mcp.example.org:443", "https://web.example.org:8443") == 403
    assert authorize("mcp.example.org:443", "HTTPS://WEB.EXAMPLE.ORG:443") == 200


def test_loopback_checks_each_request_before_sdk(service_args, monkeypatch):
    import httpx2

    from kmdr.frontend.mcp.http import safety

    args, listener = service_args
    args.allow_host.append("mcp.example.org:443")
    args.allow_origin.append("https://mcp.example.org")
    dispatched = []
    dispatch = safety.dispatch

    async def observe(app, scope, receive, send):
        assert all(name.lower() != b"authorization" for name, _ in scope["headers"])
        dispatched.append(scope["path"])
        await dispatch(app, scope, receive, send)

    monkeypatch.setattr(safety, "dispatch", observe)

    async def exercise():
        # 真正替换并重开隔离配置；旧令牌不能在新服务期通过。
        new = ServiceToken("B" * 43)
        async with KmdrEngine() as engine:
            credentials = engine.get(ServiceCredentials)
            assert await credentials.read() == _TOKEN
            await credentials.replace(new)
        auth = ("Authorization", f"Bearer {new.value}")
        origin = ("Origin", f"http://127.0.0.1:{args.port}")
        proxy = [("Host", "mcp.example.org:443"), ("Origin", "https://mcp.example.org"), auth]
        protocol = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
        initialize = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "offline", "version": "1"}}
        async with running(args, listener) as url, httpx2.AsyncClient(headers=protocol, trust_env=False) as client:
            for verb in ("GET", "DELETE", "OPTIONS"):
                response = await client.request(verb, url)
                assert response.status_code == 401 and not dispatched
            for method, params in [("initialize", initialize), ("tools/list", {}), ("tools/call", {"name": "fixture_unknown", "arguments": {}})]:
                body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
                before = len(dispatched)
                for headers, status in [
                    ([], 401),
                    ([("Authorization", f"Bearer {_TOKEN.value}")], 401),
                    ([auth, auth], 401),
                    ([auth, origin, origin], 403),
                    ([auth, ("Origin", "https://other.example.org"), ("X-Forwarded-Proto", "https")], 403),
                    ([auth, ("Host", "other.example.org"), ("X-Forwarded-Host", f"127.0.0.1:{args.port}")], 421),
                    ([auth, ("Host", "other.example.org"), ("Forwarded", 'host="mcp.example.org:443";proto=https')], 421),
                ]:
                    response = await client.post(url, headers=headers, json=body)
                    assert response.status_code == status and not response.content
                    if status == 401:
                        assert response.headers["WWW-Authenticate"] == "Bearer"
                query = await client.post(url, params={"access_token": new.value}, headers=[auth], json=body)
                assert query.status_code == 401 and len(dispatched) == before
                # 无 Origin 的原生请求和显式允许的 HTTPS 反代均进入实际协议层。
                for headers in ([auth], proxy):
                    response = await client.post(url, headers=headers, json=body)
                    assert response.status_code == 200 and response.json()["id"] == 1
                    if method != "tools/call":
                        assert "result" in response.json()
                assert len(dispatched) == before + 2

    asyncio.run(asyncio.wait_for(exercise(), timeout=30))
