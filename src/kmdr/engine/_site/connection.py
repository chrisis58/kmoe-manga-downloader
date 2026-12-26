"""按生效的站点和请求选项装配会话。这里只建连接资源，不探测镜像或登录。"""

import asyncio
import random
from dataclasses import dataclass
from typing import Callable, Optional

from aiohttp import ClientSession, DummyCookieJar

from kmdr.kmoe.client import KmoeClient

from .._runtime.engine import _join_close
from ..errors import BusinessError
from ..requests import ConnectionOptions
from . import gateway as _gateway

_USER_AGENT = "kmdr/1.0 (https://github.com/chrisis58/kmoe-manga-downloader)"
_BROWSER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0",
)


@dataclass(repr=False)
class Connection:
    """会话和借用它的网关一起发布，失败时不留下独立缓存的会话。"""

    session: ClientSession
    gateway: _gateway.KmoeGateway

    @classmethod
    async def open(
        cls,
        base_url: str,
        options: ConnectionOptions,
        request_slots: asyncio.Semaphore,
        *,
        before_credentials: Callable[[str], None],
        before_request: Optional[Callable[[str], None]] = None,
    ) -> "Connection":
        agent = random.choice(_BROWSER_AGENTS) if options.fake_ua else _USER_AGENT
        # 使用已解析的代理，禁用环境凭证及自动 Cookie，匿名和认证请求均显式带本次身份。
        try:
            session = ClientSession(proxy=options.proxy, headers={"User-Agent": agent}, cookie_jar=DummyCookieJar(), trust_env=False)
        except ValueError:
            session = None
        if session is None:
            raise BusinessError(41, diagnostic="proxy")
        try:
            try:
                checks = {"before_request": before_request} if before_request is not None else {}
                client = KmoeClient(session, base_url, before_credentials=before_credentials, **checks)
            except ValueError:
                client = None
            if client is None:
                raise BusinessError(11)
            gateway = await _gateway.open_gateway(client, request_slots=request_slots)
            return cls(session, gateway)
        except BaseException as failure:
            # 尚未交给作用域的会话只能在这里回收。取消初始化也要等回滚结束。
            try:
                await _join_close(asyncio.create_task(session.close()))
            except Exception:
                if not isinstance(failure, asyncio.CancelledError):
                    raise
            raise

    async def aclose(self) -> None:
        try:
            await self.gateway.aclose()
        finally:
            await self.session.close()
