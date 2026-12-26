"""统一工具返回信封，限制错误与警告中允许向客户端披露的字段。"""

from __future__ import annotations

from collections.abc import Iterable
from enum import Enum
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict

from kmdr.engine import BusinessError, CapacityError, CapacityReason, ErrorInfo, Notice


class _PolicyNotice(Enum):
    CALLBACK_DISABLED = "本机已配置完成回调，MCP 下载已禁用回调"


CALLBACK_DISABLED = _PolicyNotice.CALLBACK_DISABLED
WarningCode = Notice | _PolicyNotice


def project_warnings(notices: Iterable[WarningCode]) -> list[dict]:
    known = (item for item in notices if type(item) in (Notice, _PolicyNotice))
    return [{"code": item.name, "message": item.value} for item in dict.fromkeys(known)]


def project_error(error: BusinessError | ErrorInfo) -> dict:
    """历史摘要也只信任业务码和引擎白名单诊断，不透传任意原因、提示或异常链。"""
    try:
        safe = BusinessError(error.code, diagnostic=error.diagnostic)
    except ValueError:
        safe = BusinessError(50)
    hint = {
        21: "请先停止服务，在服务机器执行 kmdr login -u USERNAME（替换为站点用户名），登录后重启服务",
        41: "请按工具参数说明检查必填项、类型和选择范围",
        46: "请根据最新书籍资料重新选择并提交",
        48: "请检查是否有其他下载使用同一目标，或联系服务管理者处理冲突",
    }.get(safe.code, safe.hint)
    if safe.code == 41 and safe.diagnostic == "dest":
        hint = "下载位置不允许，请联系服务管理者检查下载目录"
    elif safe.code == 41 and safe.diagnostic == "selection":
        hint = "请用 search_volumes 重新核对本书的卷标识"
    elif safe.code == 51 and safe.diagnostic == "FILE_ORIGIN_DENIED":
        hint = "请联系本机启动者核实文件来源。确认可信后，重启服务时用 --allow-file-origin 授权该来源，再重新提交下载"
    elif safe.code == 53 and safe.diagnostic == "BOOK_URL_INVALID":
        hint = "站点返回的书籍链接无效或来源不可信，不能用于后续查询"
    result = {"code": safe.code, "reason": safe.reason, "hint": hint, "diagnostic": safe.diagnostic}
    if isinstance(error, CapacityError) and type(error.kind) is CapacityReason:
        result.update(
            kind=error.kind.name,
            required=error.required,
            available=error.available,
            hint="请缩小下载范围" if error.kind is CapacityReason.BATCH_TOO_LARGE else "请稍后重试",
        )
    return result


class Output(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False, hide_input_in_errors=True)


class _Warning(Output):
    code: str
    message: str


class _Error(Output):
    code: int
    reason: str
    hint: str | None
    diagnostic: str | None
    kind: Literal["BATCH_TOO_LARGE", "TEMPORARILY_FULL"] | None = None
    required: int | None = None
    available: int | None = None


# 对外使用语义化类型名，保留已有客户端发现的 $defs 键名。
WarningData = _Warning
ErrorData = _Error
_Data = TypeVar("_Data", bound=Output)


class ToolResult(Output, Generic[_Data]):
    # 两字段均必返且恰有一个为空。根保持对象，旧协议无需额外 result 包装。
    model_config = ConfigDict(json_schema_extra={"oneOf": [{"properties": {key: {"type": "null"}}} for key in ("data", "error")]})

    data: _Data | None
    warnings: list[WarningData]
    error: ErrorData | None
