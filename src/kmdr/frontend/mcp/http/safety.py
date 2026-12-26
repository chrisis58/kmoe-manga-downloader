"""已鉴权的无状态 HTTP 端点：限制 JSON 输入，隔离 SDK 的回显、日志和遥测。"""

import json
import logging
import re
from contextlib import contextmanager

from pydantic_core import from_json

MAX_BODY = 1024 * 1024
_REQUEST_HEADERS = {b"host", b"origin", b"accept", b"content-type", b"mcp-protocol-version", b"mcp-method", b"mcp-name"}
_PROTOCOL_ERRORS = {
    -32700: "请求不是有效的 JSON",
    -32600: "JSON-RPC 请求无效",
    -32601: "未知方法或工具",
    -32602: "请求参数无效，请检查方法和工具定义",
    -32603: "服务内部错误",
    -32020: "协议请求头与报文不匹配",
    -32021: "客户端缺少所需能力",
    -32022: "不支持所请求的协议版本",
}


def disable_telemetry(sdk) -> None:
    """SDK 默认中间件会记录调用者提供的方法名、工具名及异常详情。"""
    from mcp.server._otel import OpenTelemetryMiddleware

    sdk.middleware[:] = [item for item in sdk.middleware if not isinstance(item, OpenTelemetryMiddleware)]


@contextmanager
def quiet_logs():
    """仅在 CLI 独占服务进程期间关闭框架日志；不改根日志和应用安全提示。"""
    namespaces = ("mcp", "uvicorn", "starlette", "asyncio", "anyio", "aiohttp", "httpx2", "httpcore", "opentelemetry")
    loggers = {logging.getLogger(name) for name in namespaces}
    # 已配置独立级别的子记录器不会继承命名空间的级别。
    for name, logger in logging.root.manager.loggerDict.copy().items():
        if name.partition(".")[0] in namespaces and isinstance(logger, logging.Logger):
            loggers.add(logger)
    levels = {logger: logger.level for logger in loggers}
    try:
        for logger in loggers:
            logger.setLevel(logging.CRITICAL + 1)
        yield
    finally:
        for logger, level in levels.items():
            logger.setLevel(level)


def _error(original: dict) -> dict:
    code = original["code"]
    if type(code) is not int:
        raise ValueError("无效的协议错误码")
    error = {"code": code, "message": _PROTOCOL_ERRORS.get(code, "协议请求失败")}
    if code == -32022:
        # 客户端需要 supported 和 requested 才能继续协商；不能原样回显任意版本头。
        data = original.get("data") or {}
        versions = [v for v in data.get("supported", []) if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v)]
        requested = data.get("requested", "")
        error["data"] = {"supported": versions, "requested": requested if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", requested) else ""}
    return error


def _tool_result(result: dict) -> dict:
    # SDK 的默认错误可含工具名、校验输入或异常文本。只使用应用投影，兼容文本与其同源。
    projection = result.get("structuredContent")
    if not isinstance(projection, dict) or projection.keys() != {"data", "warnings", "error"}:
        projection = {
            "data": None,
            "warnings": [],
            "error": {"code": 50, "reason": "内部错误", "hint": "请稍后重试", "diagnostic": None},
        }
    text = json.dumps(projection, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    reply = {"isError": projection["error"] is not None, "structuredContent": projection, "content": [{"type": "text", "text": text}]}
    # 现代协议以固定判别字段区分完成与追加输入；旧版不发送该字段。
    if result.get("resultType") == "complete":
        reply["resultType"] = "complete"
    return reply


def _response(body: bytearray) -> bytes:
    message = json.loads(body)
    reply = {"jsonrpc": "2.0", "id": message.get("id")}
    if "error" in message:
        reply["error"] = _error(message["error"])
    else:
        result = message["result"]
        reply["result"] = _tool_result(result) if "content" in result or "isError" in result else result
    return json.dumps(reply, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


async def _send(send, status, body=b""):
    headers = [(b"content-length", str(len(body)).encode()), (b"cache-control", b"no-store")]
    if body:
        headers.append((b"content-type", b"application/json"))
    if status == 405:
        headers.append((b"allow", b"POST"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def dispatch(app, scope, receive, send) -> None:
    """只允许已授权的 HTTP 请求进入 SDK，不改变协议取消及断连语义。"""
    headers = []
    length = None
    for name, value in scope["headers"]:
        name = name.lower()
        if name == b"content-length":
            if length is not None or not value.isdigit():
                return await _send(send, 400)
            if len(value) > 20 or int(value) > MAX_BODY:
                return await _send(send, 413)
            length = int(value)
        elif name in _REQUEST_HEADERS:
            headers.append((name, value))

    body = bytearray()
    while True:
        frame = await receive()
        if frame["type"] == "http.disconnect":
            return
        chunk = frame.get("body", b"")
        if len(body) + len(chunk) > MAX_BODY:
            return await _send(send, 413)
        body.extend(chunk)
        if not frame.get("more_body"):
            break
    if length is not None and length != len(body):
        return await _send(send, 400)
    # SDK 的解码器默认接受裸 NaN 和 ±Infinity。只对含候选字节的报文启用
    # 同一解码器的严格选项，保留字符串中的同名文本，普通请求无需重复解析。
    if scope.get("method") == "POST" and (b"NaN" in body or b"Infinity" in body):
        try:
            from_json(body, allow_inf_nan=False)
        except ValueError:
            error = {"jsonrpc": "2.0", "id": None, "error": _error({"code": -32700})}
            return await _send(send, 400, json.dumps(error).encode())
    headers.append((b"content-length", str(len(body)).encode()))
    pending = True

    async def replay():
        nonlocal pending
        if pending:
            pending = False
            return {"type": "http.request", "body": bytes(body)}
        return await receive()

    # 服务显式使用 json_response=True，不开放 SSE 订阅。先收齐一条回复再发布，
    # 避免框架先写出部分错误正文、随后抛出异常时已无法替换。
    status = 500
    response = bytearray()

    async def collect(frame):
        nonlocal status
        if frame["type"] == "http.response.start":
            status = frame["status"]
            if any(k.lower() == b"content-type" and v.startswith(b"text/event-stream") for k, v in frame.get("headers", ())):
                raise ValueError("服务未开放事件流")
        elif frame["type"] == "http.response.body":
            response.extend(frame.get("body", b""))

    try:
        await app({**scope, "headers": headers, "query_string": b""}, replay, collect)
        payload = _response(response) if response and status < 500 else b""
    except Exception:
        # 不回显 SDK、路由、JSON 编解码或应用内部异常；取消仍由调用方处理。
        payload = b""
        if status < 400:
            status = 500
    await _send(send, status, payload)
