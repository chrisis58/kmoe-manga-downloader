"""传输边界不公开 SDK 默认诊断、未投影的兼容文本或框架日志。"""

import asyncio
import json
import logging
from unittest.mock import AsyncMock

import pytest

from kmdr.frontend.mcp.http import safety
from tests.mcp.support import running

MARK = "fixture-private-marker"


async def _dispatch(app, headers, chunks):
    scope = {"type": "http", "headers": headers, "query_string": MARK.encode()}
    frames = [{"type": "http.request", "body": data, "more_body": i < len(chunks) - 1} for i, data in enumerate(chunks)]
    receive = AsyncMock(side_effect=[*frames, {"type": "http.disconnect"}])
    send = AsyncMock()
    await safety.dispatch(app, scope, receive, send)
    assert MARK not in str(send.call_args_list)
    start, response = [call.args[0] for call in send.call_args_list]
    assert int(dict(start["headers"])[b"content-length"]) == len(response["body"])
    return start["status"], response["body"]


@pytest.mark.parametrize(
    ("length", "chunks", "status"),
    [
        ([str(safety.MAX_BODY + 1)], [], 413),
        ([], [b"x" * safety.MAX_BODY, b"x"], 413),
        (["1"], [b"x", b"x" * safety.MAX_BODY], 413),
        (["1", "1"], [b"x"], 400),
        (["2"], [b"x"], 400),
        ([MARK], [], 400),
    ],
)
def test_reject_before_sdk(length, chunks, status):
    sdk = AsyncMock()
    headers = [(b"content-length", n.encode()) for n in length]
    assert asyncio.run(_dispatch(sdk, headers, chunks)) == (status, b"")
    sdk.assert_not_awaited()


def test_body_at_limit_and_disconnect_after_replay():
    async def sdk(scope, receive, send):
        assert MARK not in str(scope)
        assert dict(scope["headers"])[b"mcp-method"] == b"ping"
        assert (await receive())["body"] == b"x" * safety.MAX_BODY
        assert await receive() == {"type": "http.disconnect"}
        await send({"type": "http.response.start", "status": 202, "headers": [(b"set-cookie", MARK.encode())]})
        await send({"type": "http.response.body", "body": b""})

    headers = [(key, MARK.encode()) for key in (b"cookie", b"x-forwarded-host", b"authorization", b"traceparent", b"x-private")]
    headers.append((b"mcp-method", b"ping"))
    assert asyncio.run(_dispatch(sdk, headers, [b"x", b"x" * (safety.MAX_BODY - 1)])) == (202, b"")


def test_partial_response_replaced_on_exception_and_cancellation_propagates():
    async def sdk(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": MARK.encode(), "more_body": True})
        raise RuntimeError(MARK)

    assert asyncio.run(_dispatch(sdk, [], [b"{}"])) == (500, b"")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_dispatch(AsyncMock(side_effect=asyncio.CancelledError), [], [b"{}"]))


@pytest.mark.parametrize("kind", ["protocol", "negotiation", "tool", "projected"])
def test_sdk_echo_and_compatibility_text(kind):
    payload = {"jsonrpc": "2.0", "id": "request-1"}
    if kind in {"protocol", "negotiation"}:
        data = {"private": MARK, "supported": ["2026-07-28"], "requested": MARK}
        payload["error"] = {"code": -32602 if kind == "protocol" else -32022, "message": MARK, "data": data}
    else:
        payload["result"] = {"content": [{"type": "text", "text": MARK}], "_meta": {"private": MARK}, "isError": True}
        if kind == "projected":
            payload["result"]["structuredContent"] = {"data": None, "warnings": [], "error": {"code": 41, "reason": "参数无效"}}

    async def sdk(scope, receive, send):
        body = json.dumps(payload).encode()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"x-debug", MARK.encode())]})
        await send({"type": "http.response.body", "body": body[:-4], "more_body": True})
        await send({"type": "http.response.body", "body": body[-4:]})

    status, data = asyncio.run(_dispatch(sdk, [], [b"{}"]))
    message = json.loads(data)
    assert status == 200 and message["id"] == "request-1" and MARK not in str(message)
    if kind == "protocol":
        assert message["error"]["code"] == -32602 and "data" not in message["error"]
    elif kind == "negotiation":
        assert message["error"]["data"] == {"supported": ["2026-07-28"], "requested": ""}
    else:
        result = message["result"]
        assert result["isError"] is True and result["structuredContent"]["error"]["code"] == (41 if kind == "projected" else 50)
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


def test_no_default_telemetry_and_logging_restored(caplog, capsys):
    from mcp.server import MCPServer
    from mcp.server._otel import OpenTelemetryMiddleware

    sdk = MCPServer("offline", log_level=None)
    keep = [item for item in sdk.middleware if not isinstance(item, OpenTelemetryMiddleware)]
    safety.disable_telemetry(sdk)
    assert keep and sdk.middleware == keep
    logger = logging.getLogger("mcp.server.streamable_http")
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        with pytest.raises(RuntimeError), safety.quiet_logs():
            try:
                raise ValueError(MARK)
            except ValueError:
                logger.exception(MARK)
                logging.getLogger("uvicorn.error").exception(MARK)
                logging.getLogger("asyncio").exception(MARK)
            logging.getLogger("kmdr.engine").warning("安全的应用提示")
            raise RuntimeError
        assert logger.isEnabledFor(logging.DEBUG)
    assert "安全的应用提示" in caplog.text
    assert MARK not in caplog.text + str(capsys.readouterr()) and "Traceback" not in caplog.text


def test_authorized_loopback_limits_body_and_sanitizes_sdk_errors(service_args, caplog, capsys, monkeypatch):
    import httpx2

    from kmdr.frontend.mcp.protocol.server import ToolServer

    async def exercise():
        headers = {
            "Authorization": "Bearer " + "A" * 43,
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "X-Private": MARK,
            "Cookie": MARK,
        }
        async with running(*service_args) as url, httpx2.AsyncClient(trust_env=False, headers=headers) as client:
            response = await client.post(url, content=b"x" * (safety.MAX_BODY + 1))
            assert response.status_code == 413 and not response.content
            invalid = ('{"method":"' + MARK).encode()
            response = await client.post(url, content=invalid)
            assert response.status_code == 400 and response.json()["error"]["code"] == -32700
            assert MARK not in response.text
            rpc = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": MARK, "arguments": {MARK: MARK}}}
            response = await client.post(url, json=rpc)
            assert response.json()["error"]["code"] == -32602
            assert MARK not in response.text + str(response.headers)
            # 跳过应用的异常映射，直接触发 SDK 默认的异常日志与兼容文本路径。
            monkeypatch.setattr(ToolServer, "call_tool", AsyncMock(side_effect=RuntimeError(MARK)))
            response = await client.post(url, json=rpc)
            result = response.json()["result"]
            assert result["isError"] and result["structuredContent"]["error"]["code"] == 50
            assert MARK not in response.text + str(response.headers)

    with safety.quiet_logs():
        asyncio.run(asyncio.wait_for(exercise(), 20))
    captured = caplog.text + str(capsys.readouterr())
    assert MARK not in captured and "A" * 43 not in captured and "Traceback" not in captured


@pytest.mark.parametrize("version", ["2025-11-25", "2026-07-28"])
def test_non_json_constants_rejected_before_tool_validation(service_args, version):
    import httpx2

    async def exercise():
        headers = {
            "Authorization": "Bearer " + "A" * 43,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": version,
        }
        params = {"name": "get_quota", "arguments": {MARK: "NaN"}}
        if version == "2026-07-28":
            headers.update({"MCP-Method": "tools/call", "MCP-Name": "get_quota"})
            params["_meta"] = {"io.modelcontextprotocol/protocolVersion": version, "io.modelcontextprotocol/clientCapabilities": {}}
        request = {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": params}
        async with running(*service_args) as url, httpx2.AsyncClient(trust_env=False, headers=headers) as client:
            for constant in ("NaN", "Infinity", "-Infinity"):
                params["arguments"][MARK] = constant
                # 同名字符串是合法 JSON，仅额外字段应被工具输入模型拒绝。
                quoted = await client.post(url, json=request)
                assert quoted.json()["result"]["structuredContent"]["error"]["code"] == 41
                body = json.dumps(request).replace(json.dumps(constant), constant)
                bad = await client.post(url, content=body.encode())
                assert bad.status_code == 400 and bad.json()["error"]["code"] == -32700
                assert MARK not in bad.text and constant not in bad.text

    asyncio.run(asyncio.wait_for(exercise(), 20))
