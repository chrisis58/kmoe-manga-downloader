"""独立协议错误；不依赖应用业务码。"""

from typing import Optional


class KmoeError(RuntimeError):
    """站点访问或响应处理失败。"""


class CommunicationError(KmoeError):
    """连接、超时、HTTP 状态或正文传输失败。"""

    def __init__(self, message: str, *, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class ResponseParseError(KmoeError):
    """站点响应无法解析；诊断标识不包含原始响应。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class SiteRejected(KmoeError):
    """站点在协议响应中明确拒绝了操作。"""

    def __init__(self, code: str, message: str, *, site_code: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.site_code = site_code
