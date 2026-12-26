"""单次取源后的文件请求。显式跟随重定向，不让 aiohttp 向下一跳转交身份。"""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Optional

from aiohttp import ClientPayloadError, ClientSession
from yarl import URL

from kmdr.kmoe._sources import DownloadSource
from kmdr.kmoe._urls import http_origin, split_url

from ..errors import BusinessError


def _target(value: str, base: Optional[URL] = None) -> URL:
    """按实际发给 aiohttp 的地址核对来源；不接受内嵌认证或有歧义的 authority。"""
    raw = split_url(value)
    url = URL(value)
    if base is not None:
        url = base.join(url)
    origin = http_origin(split_url(str(url)))
    if raw.scheme or value.startswith("//"):
        if http_origin(raw, default_scheme=base.scheme if base else "") != origin:
            raise ValueError("文件来源不明确")
    return url


class FileRequest:
    """探测、全部分片和单流回退共享同一次来源和确认点。"""

    def __init__(
        self,
        session: ClientSession,
        slots: asyncio.Semaphore,
        source: DownloadSource,
        *,
        credential_origin: Optional[str] = None,
        confirm_usage: Optional[Callable[[], None]] = None,
        validate: Optional[Callable[[], None]] = None,
        before_request: Optional[Callable[[str], None]] = None,
    ):
        self._session = session
        self._slots = slots
        self._url = _target(source.url)
        self._origin = http_origin(split_url(credential_origin)) if credential_origin else None
        self._cookies = source.cookies if http_origin(split_url(str(self._url))) == self._origin else None
        # 来源不提供任意请求头透传，特别是 Cookie、Authorization 或 Host。
        self._headers = {k: v for k, v in source.headers.items() if k.lower() in ("x-km-from", "range")}
        self._confirm = confirm_usage
        self._validate = validate
        self._before_request = before_request

    def _check(self, url: URL, authenticated: bool) -> None:
        if self._before_request is not None:
            self._before_request(str(url.origin()))
        if authenticated and self._validate is not None:
            self._validate()

    def _guard_replay(self, authenticated: bool):
        # aiohttp 对无响应的 GET 可以在同一次 get 内重发。每一跳、每个并发分片独立计次。
        sent = False

        async def guard(request, send):
            nonlocal sent
            if sent:
                self._check(request.url, authenticated)
            sent = True
            return await send(request)

        return guard

    @asynccontextmanager
    async def open(self, span: Optional[str] = None):
        headers = {**self._headers, "Accept-Encoding": "identity"}
        if span is not None:
            headers["Range"] = span
        url, cookies = self._url, self._cookies
        async with self._slots:
            for _ in range(10):
                # 等到取得名额再检查实际目标。匿名请求、跨源后续跳与重试均不复用上次授权。
                authenticated = bool(cookies)
                self._check(url, authenticated)
                options = {"middlewares": (self._guard_replay(authenticated),)} if self._before_request is not None else {}
                async with self._session.get(
                    url, headers=headers, cookies=cookies, allow_redirects=False, auto_decompress=False, **options
                ) as response:
                    response.raise_for_status()
                    status = getattr(response, "status", None)
                    if status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            raise ClientPayloadError("文件重定向缺少地址")
                        url = _target(location, url)
                        if http_origin(split_url(str(url))) != self._origin:
                            cookies = None  # 离开授权来源后，本次跳转链不再恢复身份。
                        elif cookies and url.path == "/login.php":
                            raise BusinessError(21)
                        continue
                    if status is None and any(key.lower() == "range" for key in headers):
                        raise ClientPayloadError("范围响应缺少状态")
                    if status is not None and (type(status) is not int or not 200 <= status < 300):
                        raise ClientPayloadError("文件响应状态无效")
                    if self._confirm is not None:
                        self._confirm()
                        self._confirm = None
                    yield response
                    return
        raise ClientPayloadError("文件重定向次数过多")
