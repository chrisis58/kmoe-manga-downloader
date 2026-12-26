"""独立确认可选 SDK 在离线沙箱内可通过 Streamable HTTP 往返。"""

import asyncio
import socket


def test_sdk_loopback():
    import httpx2
    import uvicorn
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.server import MCPServer

    sdk = MCPServer("offline", log_level=None)

    @sdk.tool()
    def probe() -> str:
        return "离线响应"

    async def exercise():
        app = sdk.streamable_http_app(stateless_http=True)
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, proxy_headers=False, ws="none"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            url = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
            running = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with httpx2.AsyncClient(trust_env=False) as http:
                    async with Client(streamable_http_client(url, http_client=http)) as client:
                        assert [tool.name for tool in (await client.list_tools()).tools] == ["probe"]
                        result = await client.call_tool("probe", {})
                        assert result.content[0].text == "离线响应"
            finally:
                server.should_exit = True
                await asyncio.wait_for(running, timeout=5)

    asyncio.run(asyncio.wait_for(exercise(), timeout=15))
