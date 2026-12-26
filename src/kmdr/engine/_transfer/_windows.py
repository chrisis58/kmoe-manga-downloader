"""Windows：逐级以 NT 相对句柄打开，不通过重新拼接的完整路径读写、发布或删除。"""

import ctypes as ct
import msvcrt
import os
import stat
from contextlib import ExitStack
from ctypes import wintypes as wt
from typing import Optional


class _UnicodeString(ct.Structure):
    _fields_ = [("length", wt.USHORT), ("capacity", wt.USHORT), ("buffer", wt.LPWSTR)]


class _ObjectAttributes(ct.Structure):
    _fields_ = [
        ("length", wt.ULONG),
        ("root", wt.HANDLE),
        ("name", ct.POINTER(_UnicodeString)),
        ("attributes", wt.ULONG),
        ("security", wt.LPVOID),
        ("quality", wt.LPVOID),
    ]


class _FileInfo(ct.Structure):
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


class _Rename(ct.Structure):
    _fields_ = [("replace", wt.BOOLEAN), ("root", wt.HANDLE), ("length", wt.DWORD), ("name", wt.WCHAR * 256)]


_IOStatus = ct.c_size_t * 2  # IO_STATUS_BLOCK：状态/指针联合体和 ULONG_PTR。
_nt = ct.WinDLL("ntdll")
_kernel = ct.WinDLL("kernel32", use_last_error=True)
_nt.NtCreateFile.argtypes = [wt.PHANDLE, wt.DWORD, ct.POINTER(_ObjectAttributes), wt.LPVOID, wt.LPVOID] + [wt.DWORD] * 4 + [wt.LPVOID, wt.DWORD]
_nt.NtSetInformationFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.LPVOID, wt.DWORD, wt.DWORD]
_kernel.GetFileInformationByHandle.argtypes = [wt.HANDLE, ct.POINTER(_FileInfo)]
_kernel.GetFileType.argtypes = [wt.HANDLE]
_kernel.GetDriveTypeW.argtypes = [wt.LPCWSTR]
_kernel.GetFinalPathNameByHandleW.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]
_kernel.CloseHandle.argtypes = [wt.HANDLE]

_OPEN, _CREATE, _OPEN_IF = 1, 2, 3
_DELETE = 0x10000


def _success(status: int) -> None:
    if status & 0xFFFFFFFF in (0xC0000034, 0xC000003A):  # STATUS_OBJECT_{NAME,PATH}_NOT_FOUND
        raise FileNotFoundError("下载路径不存在")
    if status & 0xFFFFFFFF == 0xC0000035:
        raise FileExistsError("下载目标已存在")
    if status != 0:
        raise OSError("无法安全访问下载目标")


def _info(handle: int) -> _FileInfo:
    info = _FileInfo()
    if _kernel.GetFileType(handle) != 1 or not _kernel.GetFileInformationByHandle(handle, ct.byref(info)):
        raise OSError("无法确认下载位置的文件类型")
    if info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("下载位置包含重解析点")
    if not info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY and info.links != 1:
        raise OSError("下载目标不是单链接普通文件")
    return info


def _open(stack: ExitStack, parent: Optional[int], name: str, *, folder: bool = False, disposition: int = _OPEN, access: int = 0) -> int:
    # 仅盘根使用绝对对象名；其余均为不含路径分隔符的单分量。
    value = "\\??\\" + name if parent is None else name
    length = len(value.encode("utf-16-le", "surrogatepass"))
    if length > 510:
        raise OSError("下载名称过长")
    text = _UnicodeString(length, length + 2, value)
    attributes = _ObjectAttributes(ct.sizeof(_ObjectAttributes), parent, ct.pointer(text), 0x40)  # OBJ_CASE_INSENSITIVE
    handle = wt.HANDLE()
    # FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT | FILE_{DIRECTORY,NON_DIRECTORY}_FILE。
    # 不共享删除，直到操作结束才释放父目录，禁止已检查的目录被移走。
    options = 0x200020 | (1 if folder else 0x40)
    _success(_nt.NtCreateFile(ct.byref(handle), access | 0x100080, ct.byref(attributes), _IOStatus(), None, 0, 3, disposition, options, None, 0))
    stack.callback(_kernel.CloseHandle, handle.value)
    info = _info(handle.value)
    if bool(info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY) != folder:
        raise OSError("下载路径类型不符")
    # FILE_NAME_NORMALIZED 展开短文件名；不允许用 8.3 名称绕过受限路径的去重键。
    buffer = ct.create_unicode_buffer(32768)
    count = _kernel.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
    if not 0 < count < len(buffer):
        raise OSError("无法确认下载路径的规范名称")
    actual = buffer.value[4:] if parent is None else os.path.basename(buffer.value)
    if os.path.normcase(actual) != os.path.normcase(name):
        raise OSError("下载路径含有别名")
    return handle.value


def directory(stack: ExitStack, parent: Optional[int], name: str, *, create: bool = False) -> int:
    if parent is None and _kernel.GetDriveTypeW(name) not in (2, 3):  # 本地可移动盘或固定盘
        raise OSError("下载根目录不在本地磁盘")
    return _open(stack, parent, name, folder=True, disposition=_OPEN_IF if create else _OPEN)


def identity(directory: int) -> tuple:
    info = _info(directory)
    if not (info.index_high or info.index_low):
        raise OSError("下载目录身份不明")
    return info.volume, info.index_high, info.index_low, info.created.dwHighDateTime, info.created.dwLowDateTime


def size(parent: int, name: str) -> int:
    with ExitStack() as stack:
        info = _info(_open(stack, parent, name))
        return (info.size_high << 32) | info.size_low


def open_fd(parent: int, name: str, mode: str) -> int:
    disposition = {"rb": _OPEN, "r+b": _OPEN, "wb": _OPEN_IF, "ab": _OPEN_IF, "xb": _CREATE}[mode]
    access = 1 if mode == "rb" else 3 if mode == "r+b" else 2  # FILE_READ_DATA 和 FILE_WRITE_DATA
    with ExitStack() as stack:
        handle = _open(stack, parent, name, disposition=disposition, access=access)
        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_APPEND if mode == "ab" else 0))
        stack.pop_all()  # 仅在 CRT 成功接管后放弃句柄所有权。
        return fd


def move(parent: int, name: str, target: int, dest: str, replace: bool) -> None:
    with ExitStack() as stack:
        handle = _open(stack, parent, name, access=_DELETE)
        # 目标名已通过上层的 size 检查（包括名称长度），只在指定目标目录下解析。
        data = _Rename(replace, target, len(dest.encode("utf-16-le", "surrogatepass")), dest)
        _success(_nt.NtSetInformationFile(handle, _IOStatus(), ct.byref(data), ct.sizeof(data), 10))  # FileRenameInformation


def remove(parent: int, name: str) -> None:
    with ExitStack() as stack:
        handle = _open(stack, parent, name, access=_DELETE)
        delete = wt.BOOLEAN(1)
        _success(_nt.NtSetInformationFile(handle, _IOStatus(), ct.byref(delete), ct.sizeof(delete), 13))  # FileDispositionInformation
