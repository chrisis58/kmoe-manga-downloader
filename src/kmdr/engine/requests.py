"""单次调用的输入。没有显式指定的下载设置由引擎合并，不以展示用的遮盖文本回填。"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Optional, Union

from kmdr.kmoe.models import BookInfo

from .views import AccountView


@dataclass(frozen=True)
class ConnectionOptions:
    proxy: Optional[str] = field(default=None, repr=False, metadata={"sensitive": True})
    fake_ua: bool = False


@dataclass(frozen=True)
class AuthRequest:
    """显式登录提供账密；默认使用已保存的身份。仅下载预检允许临时降级。"""

    username: Optional[str] = None
    password: Optional[str] = field(default=None, repr=False, metadata={"sensitive": True})
    for_download: bool = False
    auto_save: bool = True
    connection: ConnectionOptions = ConnectionOptions()


@dataclass(frozen=True)
class CatalogRequest:
    """搜索需要关键词，关注列表不需要。"""

    keyword: Optional[str] = None
    page: int = 1
    connection: ConnectionOptions = ConnectionOptions()


@dataclass(frozen=True)
class ListRequest:
    url: str = field(repr=False, metadata={"sensitive": True})
    book: Optional[BookInfo] = field(default=None, repr=False, metadata={"sensitive": True})
    connection: ConnectionOptions = ConnectionOptions()


@dataclass(frozen=True)
class StatusRequest:
    connection: ConnectionOptions = ConnectionOptions()


@dataclass(frozen=True)
class AccountListRequest:
    """只控制本次账号刷新并发。每项刷新结束后同步通知一次；回调只做轻量展示，不应阻塞。"""

    num_workers: int = 3
    connection: ConnectionOptions = ConnectionOptions()
    on_refresh: Optional[Callable[[AccountView], None]] = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class AddAccountRequest:
    username: str
    password: Optional[str] = field(repr=False, metadata={"sensitive": True})
    order: int = 0
    note: Optional[str] = None
    connection: ConnectionOptions = ConnectionOptions()


@dataclass(frozen=True)
class AccountRequest:
    """按用户名指定要移除或设为默认的池成员。"""

    username: str


@dataclass(frozen=True)
class UpdateAccountRequest(AccountRequest):
    order: Optional[int] = None
    note: Optional[str] = None


@dataclass(frozen=True)
class SetOptionsRequest:
    """保留输入顺序和重复键，供配置组件依次校验、部分保存。"""

    options: tuple[tuple[str, Union[str, int]], ...] = field(repr=False, metadata={"sensitive": True})

    def __post_init__(self):
        object.__setattr__(self, "options", tuple((key, value) for key, value in self.options))


@dataclass(frozen=True)
class UnsetRequest:
    key: str


@dataclass(frozen=True)
class ClearRequest:
    target: Literal["cookie", "option", "all"]


@dataclass(frozen=True)
class SetBaseUrlRequest:
    base_url: str = field(repr=False, metadata={"sensitive": True})


@dataclass(frozen=True)
class DownloadOptions:
    """策略由下载器绑定，并发上限属于引擎。None 与显式 retry=0 不同。"""

    dest: Optional[str] = None
    format: Optional[Literal["epub", "mobi"]] = None
    retry: Optional[int] = None
    callback: Optional[str] = field(default=None, repr=False, metadata={"sensitive": True})
    vip: bool = False
    disable_multi_part: bool = False
    try_multi_part: bool = False
    per_cred_ratio: float = 1.0
    connection: ConnectionOptions = ConnectionOptions()
