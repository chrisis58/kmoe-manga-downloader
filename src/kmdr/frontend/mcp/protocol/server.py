"""MCP 发现与调用边界。SDK 处理协议协商，不让它格式化工具参数或内部异常。"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from mcp import MCPError
from mcp.server import MCPServer
from mcp.types import INVALID_PARAMS, CallToolResult, TextContent, Tool
from pydantic import ValidationError

from kmdr.engine import AccessSummary, BusinessError, KmdrEngine

from .contracts import ToolContext, ToolSpec
from .results import ToolResult, project_error, project_warnings


def _response(model: type[ToolResult], ctx: ToolContext, *, data: dict | None = None, error: BusinessError | None = None) -> CallToolResult:
    payload = model(
        data=data,
        warnings=project_warnings(ctx._warnings),
        error=project_error(error) if error else None,
    ).model_dump(mode="json", exclude_unset=True)
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=payload, is_error=error is not None)


class ToolServer(MCPServer):
    def __init__(self, engine: KmdrEngine, startup: AccessSummary, tools: Iterable[ToolSpec]):
        super().__init__("kmdr", log_level=None, subscriptions=False)
        self._engine = engine
        self._startup = startup
        self._specs: dict[str, ToolSpec] = {}
        for spec in tools:
            if spec.name in self._specs:
                raise ValueError("不允许重复注册工具")
            self._specs[spec.name] = spec
        self._definitions = [
            Tool(
                name=spec.name,
                description=spec.description,
                input_schema=spec.arguments.model_json_schema(),
                output_schema=spec.output.model_json_schema(),
            )
            for spec in self._specs.values()
        ]

    async def list_tools(self) -> list[Tool]:
        return list(self._definitions)

    async def call_tool(self, name: str, arguments: dict[str, Any], context=None) -> CallToolResult:
        spec = self._specs.get(name)
        if spec is None:
            raise MCPError(code=INVALID_PARAMS, message="未知工具")

        output = spec.output
        ctx = ToolContext(self._engine, self._startup)
        try:
            try:
                args = spec.arguments.model_validate(arguments)
            except ValidationError:
                return _response(output, ctx, error=BusinessError(41))
            try:
                data = await spec.handler(ctx, args)
            except BusinessError as error:
                return _response(output, ctx, error=error)
            if not isinstance(data, dict):
                raise TypeError("工具未返回数据对象")
            return _response(output, ctx, data=data)
        except Exception:
            # 包括处理器和输出校验故障；取消独立传播，其他异常均不进入 SDK 回显路径。
            return _response(output, ctx, error=BusinessError(50))
