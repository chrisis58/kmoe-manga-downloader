"""只向受信任的本机调用方提供服务凭证，不经由普通配置视图。"""

import re
from dataclasses import dataclass, field
from typing import Optional

from .._runtime.context import Component, component
from ..errors import BusinessError


@dataclass(frozen=True)
class ServiceToken:
    """32 字节随机值的无填充 URL 安全编码。仅在显式配对或鉴权时读取 value。"""

    value: str = field(repr=False, metadata={"sensitive": True})

    def __post_init__(self):
        if type(self.value) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{43}", self.value):
            raise BusinessError(41)


@component
class ServiceCredentials(Component):
    """单独的本机配置能力；不要求 Configurer 实现处理秘密。"""

    async def read(self) -> Optional[ServiceToken]:
        """未启用返回 None；已配置但不可用则失败，不自动替换。"""
        config = await self._context.config()
        token, _ = await config.service_token()
        return token

    async def initialize(self, candidate: ServiceToken) -> tuple[ServiceToken, bool]:
        """返回有效令牌和本次是否首次保存；并发初始化最多一次成功创建。"""
        if type(candidate) is not ServiceToken:
            raise BusinessError(41)
        config = await self._context.config()
        return await config.service_token(candidate)

    async def replace(self, candidate: ServiceToken) -> None:
        """仅显式重置可以修复损坏的服务字段。"""
        if type(candidate) is not ServiceToken:
            raise BusinessError(41)
        config = await self._context.config()
        await config.service_token(candidate, reset=True)
