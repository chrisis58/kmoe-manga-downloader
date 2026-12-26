"""受限作用域的启动输入及本机操作；不改变独立协议调用。"""

import os
from dataclasses import dataclass, field
from typing import Optional

from ._runtime.context import Component, component
from .errors import BusinessError


@dataclass(frozen=True)
class AccessPolicy:
    """服务启动者指定的限制。额外文件来源不参与选站或站点凭证授权。"""

    start_dir: str = field(repr=False)
    dest: Optional[str] = field(default=None, repr=False)
    file_origins: tuple[str, ...] = ()

    def __post_init__(self):
        from ._site.mirrors import _configured_origin

        if type(self.start_dir) is not str or not os.path.isabs(self.start_dir) or "\0" in self.start_dir:
            raise BusinessError(41, diagnostic="dest")
        if os.name == "nt" and not os.path.splitdrive(self.start_dir)[0]:
            raise BusinessError(41, diagnostic="dest")
        if self.dest is not None and (type(self.dest) is not str or not self.dest.strip() or "\0" in self.dest):
            raise BusinessError(41, diagnostic="dest")
        if type(self.file_origins) is not tuple:
            raise BusinessError(41)
        origins = []
        for value in self.file_origins:
            origin = _configured_origin(value)
            if not origin.startswith("https://"):
                raise BusinessError(41)
            origins.append(origin)
        object.__setattr__(self, "file_origins", tuple(dict.fromkeys(origins)))


@dataclass(frozen=True)
class AccessSummary:
    """仅供服务机器提示，绝对路径不能直接投影到远程结果。"""

    path: str = field(repr=False)
    source: str


def _open_root(policy: AccessPolicy, stored: Optional[str]):
    from ._transfer.root import RestrictedRoot

    if policy.dest is not None:
        selected, source = policy.dest, "explicit"
    elif stored is not None:
        selected, source = stored, "config"
    else:
        selected, source = policy.start_dir, "cwd"
    # Windows 盘符相对路径会依赖各盘当前目录，不能作为服务的固定位置。
    drive, tail = os.path.splitdrive(selected)
    if os.name == "nt" and (bool(drive) != tail.startswith(("/", "\\")) or (drive and len(drive) != 2)):
        raise BusinessError(41, diagnostic="dest")
    # 不让 abspath 在逐级检查前消去被穿越的链接或相对路径分量。
    raw = os.path.join(policy.start_dir, selected)
    if os.pardir in (raw.replace(os.altsep, os.sep) if os.altsep else raw).split(os.sep):
        raise BusinessError(41, diagnostic="dest")
    try:
        return RestrictedRoot(os.path.normpath(raw)), source
    except (OSError, ValueError):
        pass
    raise BusinessError(41, diagnostic="dest")


@component
class RestrictedAccess(Component):
    async def initialize(self) -> AccessSummary:
        """首次调用固定受限范围。重复调用只返回同一结果。"""
        return await self._context.initialize_access()

    async def validate_book_url(self, book_url: str) -> str:
        """可信书页原样返回；不探测不可信来源，不改写链接。"""
        context = self._context
        if context.restricted_root() is None:
            raise BusinessError(11)
        return context.validate_book_url(book_url, await context.config())
