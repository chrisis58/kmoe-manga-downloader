"""离线用例共用的虚构身份与内存站点。"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

SITE = "https://mock.kmdr.invalid"
ACCOUNT = "fixture-user"
COOKIE = {"test-token": "fixture-cookie"}


class OutsideSandbox(BaseException):
    """避免旧应用把离线拦截误当成普通业务失败。"""


def mock_response(data=b"", *, text="", headers=None):
    async def chunks(_size):
        if data:
            yield data

    return SimpleNamespace(
        text=AsyncMock(return_value=text),
        headers={"content-length": str(len(data))} if headers is None else headers,
        content=SimpleNamespace(iter_chunked=chunks),
        raise_for_status=Mock(),
        request_info=SimpleNamespace(headers={}),
        status=200,
    )


class MockSite:
    """按预置路由返回响应；额外请求会失败，从不创建真实连接。"""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    @asynccontextmanager
    async def get(self, url, **kwargs):
        url = str(url)
        self.requests.append((url, kwargs))
        range_key = (url, (kwargs.get("headers") or {}).get("Range"))
        key = range_key if range_key in self.routes else url
        assert key in self.routes, f"没有为请求准备离线响应：{range_key}"
        yield self.routes[key]

    @asynccontextmanager
    async def head(self, url, **kwargs):
        key = ("HEAD", str(url))
        self.requests.append((key, kwargs))
        assert key in self.routes, f"没有为请求准备离线响应：{key}"
        yield self.routes[key]
