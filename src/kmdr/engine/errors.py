"""业务错误只携带可公开的分类、原因和提示，不复制上游异常参数或诊断链。"""

import asyncio
from dataclasses import dataclass
from enum import Enum
from typing import Optional

_REASONS = {
    10: "业务操作失败",
    11: "初始化失败",
    12: "参数解析失败",
    13: "命令行参数错误",
    14: "配置已被其他引擎占用",
    21: "登录失败或凭证失效",
    22: "额度不足",
    23: "没有可用凭证",
    24: "账号正在更新",
    31: "站点重定向",
    41: "输入校验失败",
    42: "没有可选结果",
    43: "无法交互",
    44: "内容访问受限",
    45: "旧后台任务不存在",
    46: "下载计划无效",
    47: "等待队列容量不足",
    48: "目标路径冲突",
    49: "任务记录不可用",
    50: "内部错误",
    51: "站点请求失败",
    52: "不支持范围请求",
    53: "站点数据解析失败",
}

_HINTS = {
    14: "请先结束占用同一配置的引擎",
    21: "请重新登录",
    24: "请等待账号操作收尾后重试",
    46: "请使用当前引擎重新规划",
    48: "请选择不同的目标路径",
    49: "请检查标识及其所属的引擎和保留期",
}

# 只接受固定的解析位置和参数名；不能把服务器返回的字符串当作诊断标识。
_DIAGNOSTICS = {
    41: {"num_workers", "queue_size", "history_limit", "retry", "format", "dest", "proxy", "callback", "selection", "min_interval"},
    51: {"FILE_ORIGIN_DENIED", "FILE_REQUEST_FAILED", "PART_REQUEST_FAILED", "PART_SIZE_MISMATCH", "FILE_IO_FAILED"},
    53: {
        "SEARCH_TEXT_INVALID",
        "SEARCH_RESPONSE_INVALID",
        "SEARCH_BOOK_NAME_MISSING",
        "FOLLOW_TEXT_INVALID",
        "FOLLOW_ROWS_MISSING",
        "FOLLOW_NAME_CELL_INVALID",
        "FOLLOW_BOOKS_UNRESOLVABLE",
        "BOOK_TEXT_INVALID",
        "BOOK_URL_INVALID",
        "BOOK_NAME_MISSING",
        "BOOK_ID_INPUT_MISSING",
        "BOOK_ID_VALUE_INVALID",
        "BOOK_HASH_MISSING",
        "VOLUME_JSON_INVALID",
        "VOLUME_RESPONSE_INVALID",
        "VOLUME_LIST_INVALID",
        "VOLUME_ROW_INVALID",
        "VOLUME_ID_INVALID",
        "VOLUME_NAME_INVALID",
        "VOLUME_TYPE_INVALID",
        "VOLUME_INDEX_INVALID",
        "VOLUME_SIZE_INVALID",
    },
}


@dataclass(frozen=True)
class ErrorInfo:
    """可保存在批次历史中的错误摘要，不持有异常或堆栈。"""

    code: int
    reason: str
    hint: Optional[str] = None
    diagnostic: Optional[str] = None

    def __post_init__(self):
        if type(self.code) is not int or type(self.reason) is not str:
            raise TypeError("错误摘要要求整数业务码和文本原因")
        if any(value is not None and type(value) is not str for value in (self.hint, self.diagnostic)):
            raise TypeError("错误提示与诊断标识仅接受文本")


class BusinessError(RuntimeError):
    """调用失败。只接收已知业务码；诊断标识由业务实现提供，不传原始响应。"""

    def __init__(self, code: int, *, diagnostic: Optional[str] = None):
        if type(code) is not int or code not in _REASONS:
            raise ValueError("未知业务码")
        self.code = code
        self.reason = _REASONS[code]
        self.hint = _HINTS.get(code)
        self.diagnostic = diagnostic if type(diagnostic) is str and diagnostic in _DIAGNOSTICS.get(code, ()) else None
        if self.diagnostic == "FILE_ORIGIN_DENIED":
            self.reason = "文件下载来源未授权"
        super().__init__(self.reason)

    @property
    def info(self) -> ErrorInfo:
        return ErrorInfo(self.code, self.reason, self.hint, self.diagnostic)


class ConfigInUseError(BusinessError):
    def __init__(self):
        super().__init__(14)


class AccountBusyError(BusinessError):
    def __init__(self):
        super().__init__(24)


class InvalidPlanError(BusinessError):
    def __init__(self):
        super().__init__(46)


class CapacityReason(Enum):
    BATCH_TOO_LARGE = "单批超过总上限"
    TEMPORARILY_FULL = "可用位置暂时不足"


class CapacityError(BusinessError):
    def __init__(self, kind: CapacityReason, *, required: int, available: int):
        super().__init__(47)
        self.kind = kind
        self.required = required
        self.available = available
        self.hint = "请缩小下载范围" if kind is CapacityReason.BATCH_TOO_LARGE else "请稍后重试"


class PathConflictError(BusinessError):
    def __init__(self):
        super().__init__(48)


class RecordUnavailableError(BusinessError):
    def __init__(self):
        super().__init__(49)


def _failure_info(error: BaseException, *, fallback: int = 50) -> ErrorInfo:
    """内部异常到只读摘要的单向边界。绝不格式化第三方异常或保留它的属性。"""
    if isinstance(error, asyncio.CancelledError) or not isinstance(error, Exception):
        raise error
    if isinstance(error, BusinessError):
        return error.info
    return BusinessError(fallback).info
