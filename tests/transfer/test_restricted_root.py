"""原生目录边界测试；所有链接和哨兵均位于离线沙箱。"""

import os

import pytest

from kmdr.engine._transfer import root as root_module
from kmdr.engine._transfer.root import RestrictedRoot


def test_restricted_io_and_cleanup(tmp_path):
    root = RestrictedRoot(str(tmp_path))
    assert root.path == str(tmp_path) and not list(tmp_path.iterdir())
    folder = tmp_path / "书库" / "新书"
    old = str(folder / "卷.epub.downloading")
    new = str(folder / "新卷🌱.epub")
    assert not root.exists(old)
    with pytest.raises(FileNotFoundError):
        root.size(old)
    root.makedirs(str(folder))
    root.makedirs(str(folder))
    with root.open(old, "xb") as stream:
        stream.write(b"abc")
    with pytest.raises(FileExistsError):
        root.open(old, "xb")
    with root.open(old, "ab") as stream:
        stream.write(b"def")
    root.truncate(old, 4)
    with root.open(old, "rb") as stream:
        assert stream.read() == b"abcd"
    assert root.size(old) == 4
    with root.open(new, "wb") as stream:
        stream.write(b"other")
    with pytest.raises(FileExistsError):
        root.rename(old, new)
    root.replace(old, new)
    assert not root.exists(old) and root.size(new) == 4
    with root.open(new, "wb") as stream:
        stream.write(b"a")
    root.rename(new, old)
    assert root.size(old) == 1
    root.remove(old)
    assert not root.exists(old)
    folder.rmdir()  # 失败和成功路径都必须释放目录句柄。


@pytest.fixture
def locations(tmp_path):
    base = tmp_path / "root"
    base.mkdir()
    outside = tmp_path / "root-other"
    outside.mkdir()
    sentinel = outside / "data"
    sentinel.write_bytes(b"sentinel")
    return RestrictedRoot(str(base)), base, sentinel


def _reject_file(root, path, base, sentinel):
    other = base / "source"
    other.write_bytes(b"source")
    for operation in (root.exists, root.size, root.remove):
        with pytest.raises(OSError):
            operation(path)
    with pytest.raises(OSError):
        root.truncate(path, 1)
    for mode in ("rb", "wb", "ab", "xb"):
        with pytest.raises(OSError):
            with root.open(path, mode):
                pytest.fail("不应获得受限文件流")
    for move in (root.rename, root.replace):
        with pytest.raises(OSError):
            move(str(other), path)
        with pytest.raises(OSError):
            move(path, str(base / "unpublished"))
    assert not (base / "unpublished").exists()
    assert other.read_bytes() == b"source"
    assert sentinel.read_bytes() == b"sentinel"


def _redirect(alias, target):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(alias))
    else:
        alias.symlink_to(target, target_is_directory=True)


def test_directory_retarget_after_check(locations):
    root, base, sentinel = locations
    folder = base / "book"
    folder.mkdir()
    path = str(folder / "data")
    assert not root.exists(path)
    folder.rename(base / "previous")
    _redirect(folder, sentinel.parent)
    with pytest.raises(OSError):
        RestrictedRoot(str(folder))
    with pytest.raises(OSError):
        root.makedirs(str(folder / "new"))
    with pytest.raises(OSError):
        root.exists(str(folder / "absent"))
    _reject_file(root, path, base, sentinel)
    assert list(sentinel.parent.iterdir()) == [sentinel]


def test_root_disappears_or_changes_identity(locations):
    root, base, sentinel = locations
    base.rename(base.with_name("previous"))
    with pytest.raises(OSError):
        root.exists(str(base / "data"))
    base.mkdir()
    _reject_file(root, str(base / "data"), base, sentinel)
    base.rename(base.with_name("changed"))
    _redirect(base, sentinel.parent)
    with pytest.raises(OSError):
        root.exists(str(base / "data"))


def test_reject_hard_links_before_open_or_mutation(locations):
    root, base, sentinel = locations
    link = base / "data"
    os.link(sentinel, link)
    _reject_file(root, str(link), base, sentinel)
    assert link.samefile(sentinel)


def test_reject_traversal_and_sibling_prefix(locations):
    root, base, sentinel = locations
    for path in (str(sentinel), str(base / ".." / sentinel.parent.name / sentinel.name), "data", str(base / "x\0y"), str(base / "data") + os.sep):
        _reject_file(root, path, base, sentinel)
    for path in ("", "relative", str(sentinel), str(base / "missing")):
        with pytest.raises(OSError):
            RestrictedRoot(path)


def test_root_must_be_writable(tmp_path, monkeypatch):
    def deny(*args):
        raise PermissionError("不可写")

    monkeypatch.setattr(root_module._native, "open_fd", deny)
    with pytest.raises(PermissionError):
        RestrictedRoot(str(tmp_path))
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX 原生链接和管道")
def test_posix_rejects_symlink_and_fifo(locations):
    root, base, sentinel = locations
    link = base / "link"
    link.symlink_to(sentinel)
    _reject_file(root, str(link), base, sentinel)
    assert link.is_symlink()
    dangling = base / "dangling"
    dangling.symlink_to(sentinel.parent / "absent")
    _reject_file(root, str(dangling), base, sentinel)
    assert dangling.is_symlink() and not dangling.exists()
    fifo = base / "fifo"
    os.mkfifo(fifo)
    _reject_file(root, str(fifo), base, sentinel)


@pytest.mark.skipif(os.name != "nt", reason="Windows 原生重解析点及别名")
def test_windows_rejects_reparse_leaf_and_aliases(locations):
    root, base, sentinel = locations
    junction = base / "junction"
    _redirect(junction, sentinel.parent)
    _reject_file(root, str(junction), base, sentinel)
    for name in ("NUL", "com1.txt", "lpt¹", "con .epub", "data ", "data.", "data:stream", "data::$DATA", "a*"):
        with pytest.raises(OSError):
            root.exists(str(base / name))
    for prefix in ("\\\\?\\", "\\\\.\\", "\\\\server\\share\\"):
        with pytest.raises(OSError):
            RestrictedRoot(prefix + str(base))


@pytest.mark.skipif(os.name != "nt", reason="Windows 原生短文件名")
def test_windows_rejects_existing_short_name(locations):
    import ctypes as ct

    root, base, _ = locations
    target = base / "long-temporary-file.epub"
    target.write_bytes(b"long")
    short = ct.create_unicode_buffer(32768)
    length = ct.windll.kernel32.GetShortPathNameW(str(target), short, len(short))
    assert 0 < length < len(short)
    alias = os.path.basename(short.value)
    if alias == target.name:
        pytest.skip("当前卷未生成短文件名")
    with pytest.raises(OSError):
        root.exists(str(base / alias))
