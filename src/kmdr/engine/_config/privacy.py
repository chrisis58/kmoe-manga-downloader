"""在配置 I/O 线程内只读核验私有性；不替用户修正权限。"""

import os
import stat
from pathlib import Path


def _require(condition) -> None:
    if not condition:
        raise PermissionError("无法确认配置文件及其目录为当前用户私有。")


def _check_posix(info: os.stat_result, uid: int, *, directory: bool) -> None:
    _require(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    allowed = 0o700 if directory else 0o600
    _require(info.st_uid == uid and not stat.S_IMODE(info.st_mode) & ~allowed)


if os.name == "nt":
    import ctypes as ct
    from contextlib import contextmanager
    from ctypes import wintypes as wt

    class _FileInfo(ct.Structure):
        """BY_HANDLE_FILE_INFORMATION。"""

        _fields_ = [
            ("attributes", wt.DWORD),
            ("created", wt.FILETIME),
            ("accessed", wt.FILETIME),
            ("written", wt.FILETIME),
            ("volume", wt.DWORD),
            ("size_high", wt.DWORD),
            ("size_low", wt.DWORD),
            ("links", wt.DWORD),
            ("index_high", wt.DWORD),
            ("index_low", wt.DWORD),
        ]

    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _security = ct.WinDLL("advapi32", use_last_error=True)
    _kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    _kernel.CreateFileW.restype = wt.HANDLE
    _kernel.GetFileInformationByHandle.argtypes = [wt.HANDLE, ct.POINTER(_FileInfo)]
    _kernel.GetFileType.argtypes = [wt.HANDLE]
    _kernel.CloseHandle.argtypes = [wt.HANDLE]
    _kernel.GetCurrentProcess.restype = wt.HANDLE
    _kernel.LocalFree.argtypes = [wt.LPVOID]
    _kernel.LocalFree.restype = wt.LPVOID
    _security.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ct.POINTER(wt.HANDLE)]
    _security.GetTokenInformation.argtypes = [wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD, ct.POINTER(wt.DWORD)]
    _security.GetSecurityInfo.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD] + [ct.POINTER(wt.LPVOID)] * 5
    _security.GetSecurityInfo.restype = wt.DWORD
    _security.EqualSid.argtypes = [wt.LPVOID, wt.LPVOID]
    _security.IsWellKnownSid.argtypes = [wt.LPVOID, wt.DWORD]
    _security.IsValidAcl.argtypes = [wt.LPVOID]
    _security.GetAclInformation.argtypes = [wt.LPVOID, wt.LPVOID, wt.DWORD, wt.DWORD]
    _security.GetAce.argtypes = [wt.LPVOID, wt.DWORD, ct.POINTER(wt.LPVOID)]

    def _current_user() -> wt.LPVOID:
        token = wt.HANDLE()
        _require(_security.OpenProcessToken(_kernel.GetCurrentProcess(), 0x0008, ct.byref(token)))  # TOKEN_QUERY
        try:
            size = wt.DWORD()
            _security.GetTokenInformation(token, 1, None, 0, ct.byref(size))  # TokenUser
            _require(size.value)
            data = ct.create_string_buffer(size.value)
            _require(_security.GetTokenInformation(token, 1, data, size, ct.byref(size)))
            # TOKEN_USER 首字段为 PSID，from_buffer 使包含 SID 的缓冲区存活。
            return wt.LPVOID.from_buffer(data)
        finally:
            _kernel.CloseHandle(token)

    def _trusted(user, sid) -> bool:
        # 当前用户、LocalSystem、内置 Administrators。不根据显示名或本机组成员推测。
        return bool(_security.EqualSid(user, sid) or _security.IsWellKnownSid(sid, 22) or _security.IsWellKnownSid(sid, 26))

    def _public(sid) -> bool:
        # Everyone、本地、网络、交互、匿名、已认证用户、内置 Users / Guests、所有应用包。
        return any(_security.IsWellKnownSid(sid, kind) for kind in (1, 2, 9, 11, 13, 17, 27, 28, 84))

    def _check_access(user, owner, dacl, *, directory: bool) -> bool:
        _require(user and owner)
        _require(not _public(owner) if directory else _trusted(user, owner))
        # 不存在的 DACL 与 NULL DACL 均不提供访问保护。
        _require(dacl and _security.IsValidAcl(dacl))
        info = (wt.DWORD * 3)()  # ACL_SIZE_INFORMATION
        _require(_security.GetAclInformation(dacl, info, ct.sizeof(info), 2))
        warn = False
        for index in range(info[0]):
            ace = wt.LPVOID()
            _require(_security.GetAce(dacl, index, ct.byref(ace)))
            kind, flags = (wt.BYTE * 2).from_address(ace.value)
            if kind == 1 or flags & 0x08:  # 拒绝条目或仅继承条目；实际子文件会独立检查。
                continue
            _require(kind == 0)  # 只解释普通 ACCESS_ALLOWED_ACE，不猜测条件或对象授权。
            mask = wt.DWORD.from_address(ace.value + 4).value
            sid = ace.value + 8  # ACE_HEADER 和 ACCESS_MASK 之后为内嵌 SID。
            if _trusted(user, sid):
                continue
            public = _public(sid)
            if directory and not public:
                continue
            # 允许 GENERIC_READ / EXECUTE 及相应的文件只读、执行和同步位；
            # 拒绝写入、删除子项、改权限/所有者等，也不推算拒绝条目能否抵销授权。
            _require(not mask & ~(0x80000000 | 0x20000000 | 0x1200A9))
            if not directory and mask & (0x80000000 | 0x01):  # GENERIC_READ | FILE_READ_DATA，不含只读属性。
                _require(not public)
                warn = True
        return warn

    def _check_windows_acl(handle: int, *, directory: bool) -> bool:
        owner, dacl, descriptor = wt.LPVOID(), wt.LPVOID(), wt.LPVOID()
        # SE_FILE_OBJECT；OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION。
        _require(_security.GetSecurityInfo(handle, 1, 5, ct.byref(owner), None, ct.byref(dacl), None, ct.byref(descriptor)) == 0)
        try:
            return _check_access(_current_user(), owner, dacl, directory=directory)
        finally:
            _kernel.LocalFree(descriptor)

    @contextmanager
    def _windows_object(path: Path, *, directory: bool):
        # 只取 READ_CONTROL 和 FILE_READ_ATTRIBUTES；不共享删除，打开重解析点本身而非其目标。
        flags = 0x02000000 | 0x00200000  # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
        handle = _kernel.CreateFileW(str(path), 0x20080, 3, None, 3, flags, None)
        _require(handle != wt.HANDLE(-1).value)
        try:
            info = _FileInfo()
            _require(_kernel.GetFileType(handle) == 1 and _kernel.GetFileInformationByHandle(handle, ct.byref(info)))
            _require(not info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            _require(bool(info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY) == directory)
            _require(directory or info.links == 1)
            yield _check_windows_acl(handle, directory=directory)
        finally:
            _kernel.CloseHandle(handle)


def check_private(path: Path) -> bool:
    """检查配置或同目录临时文件；额外的非公共只读授权返回 True，危险权限抛出 OSError。"""
    if os.name == "nt":
        with _windows_object(path.parent, directory=True), _windows_object(path, directory=False) as warn:
            return warn
    _require(os.name == "posix")
    uid = os.geteuid()
    _check_posix(path.parent.lstat(), uid, directory=True)
    _check_posix(path.lstat(), uid, directory=False)
    return False
