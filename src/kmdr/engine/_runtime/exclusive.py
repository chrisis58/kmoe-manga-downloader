"""配置目标与系统独占。路径解析及锁的取得由引擎交给工作线程。"""

import hashlib
import os
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..errors import BusinessError, ConfigInUseError


def _config_path() -> Path:
    return Path.home() / ".kmdr"


def _resolve(source: Path) -> Path:
    # 只允许最终文件尚不存在；父目录、别名或权限不明确时不能猜测锁名。
    path = source
    for _ in range(40):
        parent = path.parent.resolve(strict=True)
        # 部分 Windows Python 3.9 会在解析已存在的父目录时移除扩展前缀。
        # 先恢复调用方的路径语义，再拼接尚未创建的字面文件名，否则尾点和空格会被 Win32 折叠。
        if os.name == "nt" and path.drive.startswith("\\\\?\\") and not parent.drive.startswith("\\\\?\\"):
            name = str(parent)
            parent = Path("\\\\?\\UNC\\" + name[2:] if name.startswith("\\\\") else "\\\\?\\" + name)
        path = parent / path.name
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if not parent.is_dir():
                raise
            # 首次建档还不能借助文件句柄取得规范名。普通 Win32 路径会忽略
            # 末尾的空格和点；扩展路径保留字面文件名，不能同样裁剪。
            if os.name == "nt" and not path.drive.startswith("\\\\?\\"):
                name = path.name.rstrip(" .")
                if not name:
                    raise
                return parent / name
            return path
        if stat.S_ISLNK(mode):
            path = parent / os.readlink(path)
        elif stat.S_ISREG(mode):
            return path.resolve(strict=True)
        else:
            raise BusinessError(11)
    raise BusinessError(11)


def _key(path: Path) -> str:
    name = os.path.normcase(os.fspath(path))
    if os.name == "nt":
        # Windows readlink 可能交回带扩展前缀的替代路径，不能令同一目标分流。
        if name.startswith("\\\\?\\unc\\"):
            name = "\\\\" + name[8:]
        else:
            name = name.removeprefix("\\\\?\\")
    if sys.platform == "darwin":
        # 同一别名在默认不区分大小写、兼容分解字符的卷上也只能有一把锁。
        import unicodedata

        name = unicodedata.normalize("NFD", name).casefold()
    raw = name.encode("utf-16-le", "surrogatepass") if os.name == "nt" else os.fsencode(name)
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class ConfigTarget:
    """source 是进入时固定的原始绝对路径；读写和原子替换一律使用 path。"""

    source: Path
    path: Path

    @classmethod
    def resolve(cls, source: Path) -> "ConfigTarget":
        try:
            source = source.absolute()
            return cls(source, _resolve(source))
        except (OSError, RuntimeError, ValueError):
            pass
        # 不把可能含私有路径的异常保存在公开错误的 __context__ 上。
        raise BusinessError(11)

    def check(self) -> None:
        """读写前在 I/O 线程复核，目标改变则拒绝沿旧独占权操作新文件。"""
        if _key(self.resolve(self.source).path) != _key(self.path):
            raise BusinessError(11)


def _windows_lock(key: str) -> Callable[[], None]:
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    security = ct.WinDLL("advapi32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    security.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ct.POINTER(wt.HANDLE)]
    security.GetTokenInformation.argtypes = [wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD, ct.POINTER(wt.DWORD)]
    security.GetLengthSid.argtypes = [wt.LPVOID]
    security.GetLengthSid.restype = wt.DWORD
    kernel.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    kernel.CreateMutexW.restype = wt.HANDLE

    token = wt.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ct.byref(token)):  # TOKEN_QUERY
        raise BusinessError(11)
    try:
        size = wt.DWORD()
        security.GetTokenInformation(token, 1, None, 0, ct.byref(size))  # TokenUser
        if not size.value:
            raise BusinessError(11)
        data = ct.create_string_buffer(size.value)
        if not security.GetTokenInformation(token, 1, data, size, ct.byref(size)):
            raise BusinessError(11)
        # TOKEN_USER 首字段为 SID_AND_ATTRIBUTES，首成员即 PSID。
        sid = ct.c_void_p.from_buffer(data).value
        user = ct.string_at(sid, security.GetLengthSid(sid)).hex()
    finally:
        kernel.CloseHandle(token)

    # 不取得线程所有权，靠原子创建与句柄存续互斥；默认安全属性不可继承。
    ct.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, f"Global\\kmdr-{user}-{key}")
    error = ct.get_last_error()
    if not handle:
        raise BusinessError(11)
    if error == 183:  # ERROR_ALREADY_EXISTS，同一线程重入也失败。
        kernel.CloseHandle(handle)
        raise ConfigInUseError()

    def release():
        if not kernel.CloseHandle(handle):
            raise BusinessError(11)

    return release


def _unix_lock(target: ConfigTarget, key: str) -> Callable[[], None]:
    import fcntl

    uid = os.geteuid()
    # 与规范目标同一稳定父目录，不依赖 TMPDIR、XDG_RUNTIME_DIR 或登录会话。
    directory = target.path.parent / f".kmdr-locks-{uid}"
    directory.mkdir(mode=0o700, exist_ok=True)
    flags = os.O_CLOEXEC | os.O_NOFOLLOW
    parent = os.open(directory, flags | os.O_RDONLY | os.O_DIRECTORY)
    try:
        info = os.fstat(parent)
        if info.st_uid != uid or info.st_mode & 0o077:
            raise BusinessError(11)
        fd = os.open(key, flags | os.O_RDWR | os.O_CREAT, 0o600, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
            raise BusinessError(11)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        fd = None
    except BaseException:
        os.close(fd)
        raise
    if fd is None:
        raise ConfigInUseError()

    def release():
        os.close(fd)  # 不删除锁文件，避免下一位持有者锁到不同 inode。

    return release


def acquire() -> tuple[ConfigTarget, Callable[[], None]]:
    try:
        target = ConfigTarget.resolve(_config_path())
        key = _key(target.path)
        release = _windows_lock(key) if os.name == "nt" else _unix_lock(target, key)
        try:
            target.check()
        except BaseException:
            release()
            raise
        return target, release
    except BusinessError:
        raise
    except (OSError, ValueError, RuntimeError):
        pass
    raise BusinessError(11)
