"""单独以 --mcp 运行，证明真正的服务导入与启动不依赖终端。"""

import asyncio
import sys


def test_cold_service(service_args):
    from tests.mcp.support import running

    async def exercise():
        async with running(*service_args):
            assert "kmdr.frontend.mcp.http.server" in sys.modules
            assert not any(name.startswith(("rich", "kmdr.frontend.terminal", "kmdr.module", "kmdr.core")) for name in sys.modules)

    asyncio.run(exercise())
