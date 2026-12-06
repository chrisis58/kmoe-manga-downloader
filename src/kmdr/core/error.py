from typing import Optional
from urllib.parse import urlencode


class KmdrError(RuntimeError):
    def __init__(
        self,
        message: str,
        solution: Optional[list[str]] = None,
        *args: object,
        **kwargs: object,
    ):
        super().__init__(message, *args, **kwargs)
        self.message = message

        self._solution = (
            "" if solution is None else "\n[bold cyan]推荐解决方法:[/bold cyan] \n" + "\n".join(f"[cyan]>>> {sol}[/cyan]" for sol in solution)
        )

    def __str__(self):
        return f"{self.message}\n{self._solution}"


class InitializationError(KmdrError):
    def __init__(self, message, solution: Optional[list[str]] = None):
        super().__init__(message, solution)

    def __str__(self):
        return f"{self.message}\n{self._solution}"


class ArgsResolveError(KmdrError):
    def __init__(self, message, solution: Optional[list[str]] = None):
        super().__init__(message, solution)

    def __str__(self):
        return f"{self.message}\n{self._solution}"


class LoginError(KmdrError):
    def __init__(self, message, solution: Optional[list[str]] = None):
        super().__init__(message, solution)

    def __str__(self):
        return f"{self.message}\n{self._solution}"


class RedirectError(KmdrError):
    def __init__(self, message, new_base_url: str):
        super().__init__(message)
        self.new_base_url = new_base_url

    def __str__(self):
        return f"{self.message} 新的地址: {self.new_base_url}"


class ValidationError(KmdrError):
    def __init__(self, message, field: str):
        super().__init__(message)
        self.field = field

    def __str__(self):
        return f"{self.message} (字段: {self.field})"


class EmptyResultError(KmdrError):
    def __init__(self, message):
        super().__init__(message)


class ResponseError(KmdrError):
    def __init__(self, message, status_code: int):
        super().__init__(message)
        self.status_code = status_code

    def __str__(self):
        return f"{self.message} (状态码: {self.status_code})"


class RangeNotSupportedError(KmdrError):
    def __init__(self, message, content_range: Optional[str] = None):
        super().__init__(message)
        self.content_range = content_range

    def __str__(self):
        return (
            f"不支持分片下载：{self.message} (Content-Range: {self.content_range})"
            if self.content_range is not None
            else f"不支持分片下载：{self.message}"
        )


class HtmlResolveError(KmdrError):
    """使用稳定标识区分解析失败的位置，标识也会保留在降级警告中。"""

    _ISSUE_URL = "https://github.com/chrisis58/kmoe-manga-downloader/issues/new"

    def __init__(self, message: str, *, code: str):
        self.code = code
        super().__init__(f"({code}) {message}", None)

    def _issue_url(self) -> str:
        """生成预填了版本号与错误标识的 Issue 链接，用户点击后即可直接提交。

        只携带必填项，避免链接过长：模板标题使用 ``page_structure_change.yml``
        中定义的默认值，不再额外传入 ``title``。
        """
        from kmdr import __version__

        query = urlencode(
            {
                "template": "page_structure_change.yml",
                "app-version": __version__,
                "error-output": self.code,
            }
        )
        return f"{self._ISSUE_URL}?{query}"

    def __str__(self):
        return (
            f"页面内容解析失败：{self.message}。\n"
            "如果方便，请通过下面的链接提交 Issue（信息已预填），你的反馈能帮助 kmdr 尽快适配站点变化，感谢支持！\n"
            f"{self._issue_url()}"
        )


class NotInteractableError(KmdrError):
    def __init__(self, message):
        super().__init__(message)

    def __str__(self):
        return f"当前环境不支持交互式输入：{self.message}"


class QuotaExceededError(KmdrError):
    def __init__(self, message):
        super().__init__(message)

    def __str__(self):
        return f"配额用尽：{self.message}"


class NoCandidateCredentialError(KmdrError):
    def __init__(self, message):
        super().__init__(message)

    def __str__(self):
        return f"没有可用的凭证：{self.message}"


class ContentBlockedError(KmdrError):
    """
    内容被屏蔽错误，可能是以下两种原因：
    1. 无法在当前网络环境访问，如 https://kxx.moe/c/13663.htm
    2. 需要登录后才能访问，如 https://kzo.moe/c/0f496f.htm
    """

    def __init__(self, message, solution: Optional[list[str]] = None):
        super().__init__(message, solution)
