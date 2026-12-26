"""服务配置的原生权限证据；仅访问隔离目录，不改动系统 ACL。"""

import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile

import pytest

from kmdr.engine._config import privacy


@pytest.mark.parametrize(
    ("directory", "mode", "uid", "allowed"),
    [
        (True, 0o700, 42, True),
        (True, 0o500, 42, True),
        (True, 0o701, 42, False),
        (True, 0o770, 42, False),
        (True, 0o700, 43, False),
        (False, 0o600, 42, True),
        (False, 0o400, 42, True),
        (False, 0o700, 42, False),
        (False, 0o640, 42, False),
        (False, 0o602, 42, False),
        (False, 0o600, 43, False),
    ],
)
def test_posix_private_owner_and_mode(directory, mode, uid, allowed):
    kind = stat.S_IFDIR if directory else stat.S_IFREG
    info = os.stat_result((kind | mode, 1, 1, 1, uid, 42, 0, 0, 0, 0))
    if allowed:
        privacy._check_posix(info, 42, directory=directory)
    else:
        with pytest.raises(PermissionError):
            privacy._check_posix(info, 42, directory=directory)


def test_private_checks_open_candidate_and_replaced_file(tmp_path, private_config):
    target = tmp_path / ".kmdr"
    with NamedTemporaryFile(dir=tmp_path, delete=False) as stream:
        candidate = Path(stream.name)
        assert privacy.check_private(candidate) is False
        stream.write(b"{}")
    assert privacy.check_private(candidate) is False
    os.replace(candidate, target)
    assert privacy.check_private(target) is False
    assert target.read_bytes() == b"{}"


def test_private_rejects_missing_directory_and_multiple_links(tmp_path, private_config):
    target = tmp_path / ".kmdr"
    with pytest.raises(OSError):
        privacy.check_private(target)
    directory = tmp_path / "directory"
    directory.mkdir(mode=0o700)
    with pytest.raises(OSError):
        privacy.check_private(directory)
    target.touch(mode=0o600)
    privacy.check_private(target)
    os.link(target, tmp_path / "other")
    with pytest.raises(PermissionError):
        privacy.check_private(target)


def test_private_rejects_redirected_parent(tmp_path, private_config):
    actual = tmp_path / "actual"
    actual.mkdir(mode=0o700)
    (actual / ".kmdr").touch(mode=0o600)
    alias = tmp_path / "alias"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(actual), str(alias))
    else:
        alias.symlink_to(actual, target_is_directory=True)
    with pytest.raises(PermissionError):
        privacy.check_private(alias / ".kmdr")


@pytest.mark.skipif(os.name != "posix", reason="POSIX 原生符号链接和管道")
def test_posix_rejects_links_and_non_regular_files(tmp_path):
    target = tmp_path / ".kmdr"
    target.touch(mode=0o600)
    alias = tmp_path / "alias"
    alias.symlink_to(target)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, mode=0o600)
    for path in (alias, fifo):
        with pytest.raises(PermissionError):
            privacy.check_private(path)


@pytest.mark.skipif(os.name != "nt", reason="Windows 原生安全描述符")
@pytest.mark.parametrize(
    ("directory", "owner", "acl", "warning"),
    [
        (False, "user", "D:P(A;;FA;;;user)(A;;FA;;;SY)(A;;FA;;;BA)", False),
        (False, "SY", "D:(D;;FA;;;WD)(A;;FR;;;user)", False),
        (False, "BA", "D:(A;;FA;;;user)(A;;0x80;;;WD)", False),
        (False, "other", "D:(A;;FA;;;user)", None),
        (False, "user", "D:(A;;FR;;;other)", True),
        (False, "BA", "D:(A;ID;0x1200a9;;;other)", True),
        (False, "user", "D:(A;;GR;;;other)(A;;FA;;;user)", True),
        (False, "SY", "D:(A;;FR;;;other)(A;;0x1;;;WD)", None),
        (False, "user", "", None),
        (False, "user", "D:NO_ACCESS_CONTROL", None),
        (False, "user", "D:(A;;FR;;;WD)", None),
        (False, "user", "D:(A;ID;FW;;;BU)", None),
        (False, "user", "D:(A;;GR;;;BU)", None),
        (False, "user", "D:(A;;FR;;;AN)", None),
        (False, "user", "D:(A;;FR;;;S-1-15-2-1)", None),
        (False, "user", "D:(A;;FA;;;user)(A;OICI;FR;;;AU)", None),
        (False, "user", "D:(A;;FA;;;other)", None),
        (False, "user", "D:(A;;FW;;;other)", None),
        (False, "user", "D:(A;;WD;;;other)", None),
        (False, "user", "D:(A;;WO;;;other)", None),
        (False, "user", "D:(A;;SD;;;other)", None),
        (True, "other", "D:(A;;FRFX;;;BU)(A;;GR;;;WD)(A;;0x1;;;AU)", False),
        (True, "SY", "D:(A;OICIIO;FA;;;WD)(A;;FA;;;user)", False),
        (True, "user", "D:(A;;FR;;;other)(A;;FA;;;BA)", False),
        (True, "WD", "D:(A;;FR;;;user)", None),
        (True, "user", "D:(A;;0x40;;;WD)", None),  # FILE_DELETE_CHILD
        (True, "BA", "D:(A;;0x2;;;BU)", None),  # FILE_ADD_FILE
        (True, "user", "D:(A;;WD;;;AU)", None),
        (True, "user", "D:(A;;GW;;;WD)", None),
        (True, "user", "D:NO_ACCESS_CONTROL", None),
    ],
)
def test_windows_security_descriptor(directory, owner, acl, warning):
    import ctypes as ct

    # 只在内存中构造安全描述符，用组字段传递虚构的调用方 SID。
    security = ct.WinDLL("advapi32")
    sddl = f"O:{owner}G:user{acl}".replace("user", "S-1-5-21-10-20-30-1001").replace("other", "S-1-5-21-40-50-60-1002")
    descriptor = ct.c_void_p()
    assert security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ct.byref(descriptor), None)
    try:
        user, owner_sid, dacl = ct.c_void_p(), ct.c_void_p(), ct.c_void_p()
        defaulted, present = ct.c_int(), ct.c_int()
        assert security.GetSecurityDescriptorOwner(descriptor, ct.byref(owner_sid), ct.byref(defaulted))
        assert security.GetSecurityDescriptorGroup(descriptor, ct.byref(user), ct.byref(defaulted))
        assert security.GetSecurityDescriptorDacl(descriptor, ct.byref(present), ct.byref(dacl), ct.byref(defaulted))
        if warning is None:
            with pytest.raises(PermissionError):
                privacy._check_access(user, owner_sid, dacl, directory=directory)
        else:
            assert privacy._check_access(user, owner_sid, dacl, directory=directory) is warning
    finally:
        privacy._kernel.LocalFree(descriptor)


@pytest.mark.skipif(os.name != "nt", reason="Windows 临时文件的额外只读授权")
def test_windows_candidate_reports_file_warning(tmp_path, monkeypatch):
    checked = []

    def warning(handle, *, directory):
        checked.append(directory)
        return not directory

    monkeypatch.setattr(privacy, "_check_windows_acl", warning)
    with NamedTemporaryFile(dir=tmp_path, delete=False) as stream:
        assert privacy.check_private(Path(stream.name)) is True
    assert checked == [True, False]


def _check_by_name(path, *, directory):
    """从路径另取原生描述符，验证按句柄查询并返回的结果；不假定运行器 ACL。"""
    import ctypes as ct

    security = ct.WinDLL("advapi32")
    size = ct.c_ulong()
    security.GetFileSecurityW(str(path), 5, None, 0, ct.byref(size))
    descriptor = ct.create_string_buffer(size.value)
    assert security.GetFileSecurityW(str(path), 5, descriptor, size, ct.byref(size))
    owner, dacl = ct.c_void_p(), ct.c_void_p()
    defaulted, present = ct.c_int(), ct.c_int()
    assert security.GetSecurityDescriptorOwner(descriptor, ct.byref(owner), ct.byref(defaulted))
    assert security.GetSecurityDescriptorDacl(descriptor, ct.byref(present), ct.byref(dacl), ct.byref(defaulted))
    return privacy._check_access(privacy._current_user(), owner, dacl, directory=directory)


@pytest.mark.skipif(os.name != "nt", reason="Windows 原生隔离目录权限")
def test_windows_native_sandbox(tmp_path):
    target = tmp_path / ".kmdr"
    with NamedTemporaryFile(dir=tmp_path, delete=False) as stream:
        candidate = Path(stream.name)
        stream.write(b"{}")
    try:
        assert _check_by_name(tmp_path, directory=True) is False
        warning = _check_by_name(candidate, directory=False)
    except PermissionError:
        with pytest.raises(PermissionError):
            privacy.check_private(candidate)
    else:
        assert privacy.check_private(candidate) is warning
        os.replace(candidate, target)
        assert privacy.check_private(target) is warning
        assert target.read_bytes() == b"{}"
