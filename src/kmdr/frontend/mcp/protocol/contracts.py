"""工具组提供的声明和单次调用上下文，不持有 SDK 或 HTTP 对象。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from kmdr.engine import AccessSummary, KmdrEngine

from .inputs import Arguments
from .results import ToolResult, WarningCode


@dataclass
class ToolContext:
    """每次调用独有，既不包含服务凭证，也不保存在引擎组件上。"""

    engine: KmdrEngine
    startup: AccessSummary
    _warnings: list[WarningCode] = field(default_factory=list, init=False)

    def warn(self, *notices: WarningCode) -> None:
        self._warnings.extend(notices)


_Args = TypeVar("_Args", bound=Arguments)


@dataclass(frozen=True)
class ToolSpec(Generic[_Args]):
    """发现和调用共用一份定义，避免处理器、说明和校验模型分开维护。"""

    name: str
    arguments: type[_Args]
    output: type[ToolResult]
    handler: Callable[[ToolContext, _Args], Awaitable[dict]]
    description: str
