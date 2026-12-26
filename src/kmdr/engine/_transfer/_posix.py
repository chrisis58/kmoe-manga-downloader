"""POSIX：只在逐级校验过的父目录描述符下操作单个名称。"""

import os
import stat
from contextlib import ExitStack, suppress
from typing import Optional


def directory(stack: ExitStack, parent: Optional[int], name: str, *, create: bool = False) -> int:
    if parent is None and not (
        hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and {os.open, os.stat, os.mkdir, os.rename, os.unlink} <= os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
    ):
        raise OSError("本机不支持受限目录访问")
    if create:
        with suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=parent)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def identity(directory: int) -> tuple:
    info = os.fstat(directory)
    if not info.st_ino:
        raise OSError("下载目录身份不明")
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)


def _check(parent: int, info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_dev != os.fstat(parent).st_dev:
        raise OSError("下载目标不是受限目录内的单链接普通文件")


def size(parent: int, name: str) -> int:
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    _check(parent, info)
    return info.st_size


def open_fd(parent: int, name: str, mode: str) -> int:
    # 先排除设备和管道，再核对实际打开的对象；写入前不会截断既有文件。
    with suppress(FileNotFoundError):
        size(parent, name)
    flags = {
        "rb": os.O_RDONLY,
        "r+b": os.O_RDWR,
        "wb": os.O_WRONLY | os.O_CREAT,
        "ab": os.O_WRONLY | os.O_CREAT | os.O_APPEND,
        "xb": os.O_WRONLY | os.O_CREAT | os.O_EXCL,
    }
    fd = os.open(name, flags[mode] | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
    try:
        _check(parent, os.fstat(fd))
        return fd
    except BaseException:
        os.close(fd)
        raise


def move(parent: int, name: str, target: int, dest: str, replace: bool) -> None:
    # 目标已由上层按发布或替换语义校验；renameat 不跟随最后一个分量。
    size(parent, name)
    os.rename(name, dest, src_dir_fd=parent, dst_dir_fd=target)


def remove(parent: int, name: str) -> None:
    size(parent, name)
    os.unlink(name, dir_fd=parent)
