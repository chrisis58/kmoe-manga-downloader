"""启动真实 ASGI 生命周期和回环 HTTP；不加载终端或用户设置。"""

import asyncio
import json
from contextlib import asynccontextmanager


def call_packet(args, version, name, arguments):
    """供半包、主动断连等不能由 SDK 控制发送时机的回环用例使用。"""
    assert args.host == "127.0.0.1"
    params = {"name": name, "arguments": arguments}
    if version == "2026-07-28":
        params["_meta"] = {"io.modelcontextprotocol/protocolVersion": version, "io.modelcontextprotocol/clientCapabilities": {}}
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}).encode()
    headers = (
        f"POST /mcp HTTP/1.1\r\nHost: {args.host}:{args.port}\r\nAuthorization: Bearer {'A' * 43}\r\n"
        f"MCP-Protocol-Version: {version}\r\nMCP-Method: tools/call\r\nMCP-Name: {name}\r\n"
        f"Accept: application/json, text/event-stream\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    )
    return headers.encode() + body


async def post_call(url, name, arguments):
    """直接控制 HTTP 连接的取消或检查停服状态码。"""
    import httpx2

    assert url.startswith("http://127.0.0.1:")
    headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + "A" * 43, "MCP-Protocol-Version": "2025-11-25"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    async with httpx2.AsyncClient(trust_env=False, timeout=10) as client:
        return await client.post(url, headers=headers, json=body)


@asynccontextmanager
async def running(args, listener):
    from kmdr.frontend.mcp.http.server import ServiceApp, make_server

    app = ServiceApp(args)
    server = make_server(app)
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:

        async def wait_ready():
            while not server.started:
                if task.done():
                    await task
                    raise AssertionError("服务未启动")
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait_ready(), 10)
        yield f"http://127.0.0.1:{args.port}/mcp"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


@asynccontextmanager
async def connect(url, *, token="A" * 43):
    """只向当前测试已启动的回环服务交付虚构令牌。"""
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    assert url.startswith("http://127.0.0.1:")
    async with httpx2.AsyncClient(headers={"Authorization": "Bearer " + token}, trust_env=False) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield client


async def call(client, name, arguments, *, error=None):
    """检查协议成功/业务错误的共同契约，返回含警告的完整结构化投影。"""
    result = await client.call_tool(name, arguments)
    payload = result.structured_content
    assert payload == json.loads(result.content[0].text)
    assert set(payload) == {"data", "warnings", "error"}
    if error is None:
        assert not result.is_error and payload["error"] is None and payload["data"] is not None
    else:
        assert result.is_error and payload["error"]["code"] == error and payload["data"] is None
    return payload
