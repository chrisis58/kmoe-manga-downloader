"""受限传输的同步文件入口：每次从盘根重开并校验目录，不在任务之间保存句柄。"""

import os
import re
from contextlib import ExitStack
from typing import BinaryIO
from uuid import uuid4

if os.name == "nt":
    from . import _windows as _native
else:
    from . import _posix as _native


def _parts(path: str) -> tuple[str, ...]:
    """先按原始分量拒绝穿越或别名，不用 realpath 探测未授权的路径。"""
    if not isinstance(path, str) or not path or "\0" in path:
        raise OSError("下载路径无效")
    drive, tail = os.path.splitdrive(path)
    if os.name == "nt":
        if not re.fullmatch("[A-Za-z]:", drive):
            raise OSError("下载位置必须使用本地盘符")
        tail = tail.replace("/", "\\")
    if not tail.startswith(os.sep) or tail.startswith(os.sep * 2):
        raise OSError("下载位置必须为绝对路径")
    parts = tuple(part for part in tail.split(os.sep) if part)
    for part in parts:
        if part in (".", ".."):
            raise OSError("下载路径包含相对分量")
        if os.name == "nt":
            device = part.partition(".")[0].rstrip(" ").upper()
            if (
                re.search(r'[\x00-\x1f<>:"|?*]', part)
                or part.endswith((" ", "."))
                or re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]", device)
            ):
                raise OSError("下载路径包含保留名称或别名")
    return (drive + os.sep, *parts)


class RestrictedRoot:
    """只接受根内绝对路径；文件必须是单链接普通文件。"""

    def __init__(self, path: str):
        self._base = _parts(path)
        with ExitStack() as stack:
            root = self._walk_root(stack)
            self._identity = _native.identity(root)
            # 用独占新文件核实当前进程确有写入、清理权限，不能仅看权限位。
            probe = f".kmdr-{uuid4().hex}.tmp"
            fd = _native.open_fd(root, probe, "xb")
            try:
                os.close(fd)
            finally:
                _native.remove(root, probe)

    @property
    def path(self) -> str:
        return os.path.join(*self._base)

    def _walk_root(self, stack: ExitStack) -> int:
        directory = _native.directory(stack, None, self._base[0])
        for part in self._base[1:]:
            directory = _native.directory(stack, directory, part)
        return directory

    def _parent(self, stack: ExitStack, path: str, *, create: bool = False) -> tuple[int, str]:
        parts = _parts(path)
        if path != os.path.join(*parts) or parts[: len(self._base)] != self._base or (not create and len(parts) == len(self._base)):
            raise OSError("下载位置不在指定根目录内")
        try:
            directory = self._walk_root(stack)
            if _native.identity(directory) != self._identity:
                raise OSError("下载根目录身份已改变")
        except FileNotFoundError:
            # 不能将根丢失当成目标尚不存在或断点长度为零。
            raise OSError("下载根目录已失效") from None
        relative = parts[len(self._base) :]
        for part in relative if create else relative[:-1]:
            directory = _native.directory(stack, directory, part, create=create)
            if _native.identity(directory)[0] != self._identity[0]:
                raise OSError("下载路径跨越文件系统")
        return directory, parts[-1]

    def makedirs(self, path: str) -> None:
        with ExitStack() as stack:
            self._parent(stack, path, create=True)

    def exists(self, path: str) -> bool:
        try:
            self.size(path)
        except FileNotFoundError:
            return False
        return True

    def size(self, path: str) -> int:
        with ExitStack() as stack:
            return _native.size(*self._parent(stack, path))

    def open(self, path: str, mode: str) -> BinaryIO:
        if mode not in ("rb", "wb", "ab", "xb", "r+b"):
            raise OSError("不支持的受限文件模式")
        with ExitStack() as stack:
            fd = _native.open_fd(*self._parent(stack, path), mode)
        try:
            # wb 只能在核对已打开的文件之后截断，不能在路径打开时使用 O_TRUNC。
            if mode == "wb":
                os.ftruncate(fd, 0)
            return os.fdopen(fd, mode)
        except BaseException:
            os.close(fd)
            raise

    def truncate(self, path: str, length: int) -> None:
        with self.open(path, "r+b") as stream:
            stream.truncate(length)

    def _move(self, src: str, dst: str, replace: bool) -> None:
        with ExitStack() as stack:
            source = self._parent(stack, src)
            target = self._parent(stack, dst)
            try:
                _native.size(*target)
            except FileNotFoundError:
                pass
            else:
                if not replace:
                    raise FileExistsError("发布目标已存在")
            _native.move(*source, *target, replace)

    def replace(self, src: str, dst: str) -> None:
        self._move(src, dst, True)

    def rename(self, src: str, dst: str) -> None:
        self._move(src, dst, False)

    def remove(self, path: str) -> None:
        with ExitStack() as stack:
            _native.remove(*self._parent(stack, path))
