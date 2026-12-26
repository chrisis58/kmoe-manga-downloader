"""离线验证专用设施的拒绝路径；不启动真实子进程。"""

import os
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests import _offline_pair_worker as worker
from tests import offline_pair as pair
from tests.offline_support import OutsideSandbox


@pytest.mark.parametrize("line", [b"", b"held", b"\xff\n", b"a" * pair.FRAME_LIMIT + b"\n"])
def test_invalid_protocol_frames_fail_closed(line):
    with pytest.raises(pair.PairError):
        pair._frame(BytesIO(line))


@pytest.mark.parametrize("message", ["failed-OutsideSandbox-85", "failed-ValueError-99-private-details"])
def test_worker_failure_diagnostic_only_accepts_type_and_line(message):
    peer = pair._Peer("a")
    peer.messages.put_nowait(message)
    with pytest.raises(pair.PairError) as failed:
        peer.expect("ready-a", time.monotonic() + 10)
    assert (message in str(failed.value)) is (message == "failed-OutsideSandbox-85")


def test_malformed_final_message_is_not_clean_eof():
    process = SimpleNamespace(stdout=BytesIO(b"malformed"))
    peer = pair._Peer("a")
    peer.process = process
    peer._read()
    with pytest.raises(pair.PairError):
        peer.expect(None, time.monotonic() + 10)


@pytest.mark.parametrize(
    ("platform", "args", "optimize"),
    [("unknown", [], 0), ("linux", ["--root=elsewhere"], 0), ("linux", [], 1), ("win32", ["--root=elsewhere"], 0), ("win32", [], 1)],
)
def test_entry_rejects_platform_arguments_and_optimization(monkeypatch, platform, args, optimize):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "argv", ["offline_pair", *args])
    monkeypatch.setattr(sys, "flags", SimpleNamespace(optimize=optimize))
    with pytest.raises(SystemExit):
        pair._require_entry()


def test_role_guard_denies_sibling_and_link_escape(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    private, other, shared, dependencies = (root / name for name in ("a", "b", "shared", "readonly"))
    for path in (private, other, shared, dependencies):
        path.mkdir()
    target = other / "sentinel.txt"
    alias = private / "fake-alias.txt"
    original = Path.resolve

    def resolve(path, *args, **kwargs):
        return target if path == alias else original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    audit = worker._role_guard(private, shared, (dependencies,), OutsideSandbox)
    audit("open", (private / ".kmdr", "r", 0))
    audit("open", (shared / ".kmdr", "w", 1))
    audit("open", (dependencies / "module.py", "r", 0))
    for candidate in (target, alias, root / "elsewhere.txt"):
        with pytest.raises(OutsideSandbox, match="越界文件"):
            audit("open", (candidate, "r", 0))
    with pytest.raises(OutsideSandbox, match="越界文件"):
        audit("open", (dependencies / "module.py", "w", 1))
    with pytest.raises(OutsideSandbox, match="越界文件"):
        audit("os.rename", (private / "probe", target, -1, -1))
    with pytest.raises(OutsideSandbox, match="禁止创建链接"):
        audit("os.symlink", (target, alias, False))


def test_role_guard_rejects_regular_file_with_multiple_links(tmp_path):
    source = tmp_path / "original.txt"
    alias = tmp_path / "alias.txt"
    source.write_bytes(b"fixture-only")
    os.link(source, alias)
    assert worker._blocked_path(alias, False, (tmp_path,), ())


def test_role_guard_only_allows_fixed_node_read(tmp_path):
    audit = worker._role_guard(tmp_path / "a", tmp_path / "shared", (), OutsideSandbox)
    audit("open", (str(worker.NODE), "r", os.O_RDONLY))
    for name, flags in ((worker.NODE, os.O_WRONLY), (worker.NODE.with_name("README.md"), os.O_RDONLY)):
        with pytest.raises(OutsideSandbox, match="越界文件"):
            audit("open", (str(name), "w" if flags else "r", flags))


def test_restart_not_accepted_after_holder_process_exit():
    a = SimpleNamespace(process=SimpleNamespace(stdin=BytesIO(), poll=Mock(return_value=1)), expect=Mock())
    b = SimpleNamespace(process=SimpleNamespace(stdin=BytesIO(), poll=Mock(return_value=None)), expect=Mock())
    with pytest.raises(pair.PairError, match="仍存活"):
        pair._scenario(a, b, time.monotonic() + 10)
    assert a.process.stdin.getvalue() == b"hold\nrelease\n"
    assert b.process.stdin.getvalue() == b"busy\nprivate\n"


@pytest.mark.parametrize("exit_code", [0, 1, pair.CRASH_EXIT])
def test_only_expected_crash_allows_reopen(exit_code):
    a = SimpleNamespace(process=SimpleNamespace(stdin=BytesIO(), wait=Mock(return_value=exit_code)), expect=Mock())
    b = SimpleNamespace(process=SimpleNamespace(stdin=BytesIO()), expect=Mock())
    if exit_code == pair.CRASH_EXIT:
        pair._scenario(a, b, time.monotonic() + 10, crash=True)
        assert b.process.stdin.getvalue() == b"busy\nprivate\nreopen\nstop\n"
    else:
        with pytest.raises(pair.PairError, match="异常退出"):
            pair._scenario(a, b, time.monotonic() + 10, crash=True)
        assert b.process.stdin.getvalue() == b"busy\nprivate\n"
    assert a.process.stdin.getvalue() == b"hold\ncrash\n"


def test_expired_deadline_is_reported_without_retry():
    with pytest.raises(pair.PairError, match="超时"):
        pair._remaining(time.monotonic() - 1)


def test_session_temp_only_allows_one_ordinary_level(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    child = base / "session-123"
    child.mkdir()
    assert pair._session_temp(base, child) == child
    for path in (child / "extra", base.parent / "other", child / "..", "relative", base / "session-123."):
        assert pair._session_temp(base, path) == base
    file = base / "file"
    file.touch()
    with pytest.raises(pair.PairError):
        pair._session_temp(base, file)
    monkeypatch.setattr(Path, "resolve", lambda *args, **kwargs: base.parent / "escaped")
    with pytest.raises(pair.PairError):
        pair._session_temp(base, child)


def test_worker_rejects_unrelated_root_before_reading_pipe(tmp_path, monkeypatch):
    known = tmp_path / "temp"
    elsewhere = tmp_path / "elsewhere" / (pair.TEMP_PREFIX + "12345678") / "a"
    known.mkdir()
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    read = Mock()
    with pytest.raises(RuntimeError, match="工作目录不是固定角色"):
        worker._startup(read, lambda: known, pair.TEMP_PREFIX, pair.ROLES)
    read.assert_not_called()


@pytest.mark.parametrize("cannot_reap", [False, True])
def test_cleanup_waits_for_the_owned_processes(cannot_reap):
    stalled = Mock()
    stalled.poll.return_value = None
    if cannot_reap:
        stalled.wait.side_effect = subprocess.TimeoutExpired("fixed-probe", 1)
    exited = Mock()
    exited.poll.return_value = 0
    reader = SimpleNamespace(ident=None)
    peers = [SimpleNamespace(process=proc, reader=reader) for proc in (exited, stalled)]
    assert pair._reap(peers) is (not cannot_reap)
    stalled.kill.assert_called_once_with()
    exited.kill.assert_not_called()
    exited.wait.assert_called_once()
    stalled.wait.assert_called_once()


def test_unconfirmed_reaping_does_not_delete_test_root(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    root = base / (pair.TEMP_PREFIX + "12345678")
    root.mkdir()
    monkeypatch.setattr(pair, "_local_temp", lambda: base)
    monkeypatch.setattr(pair.tempfile, "mkdtemp", Mock(return_value=str(root)))
    monkeypatch.setattr(pair, "_launch", Mock(side_effect=pair.PairError("fixture-bootstrap-failed")))
    monkeypatch.setattr(pair, "_reap", Mock(return_value=False))
    delete = Mock()
    monkeypatch.setattr(pair.shutil, "rmtree", delete)
    with pytest.raises(pair.PairError, match="未清理测试根"):
        pair._run_pair(probe=True)
    assert root.is_dir()
    delete.assert_not_called()


@pytest.mark.parametrize(("failure_point", "cannot_reap"), [("wrapper", False), ("spawn", False), ("reader", False), ("reader", True)])
def test_second_role_startup_failure_reaps_only_created_handles(tmp_path, monkeypatch, failure_point, cannot_reap):
    base = tmp_path.resolve()
    root = base / (pair.TEMP_PREFIX + "12345678")
    root.mkdir()
    events = []
    started = set()
    handles = {role: Mock(stdin=BytesIO(), stdout=BytesIO()) for role in pair.ROLES}
    original_peer = pair._Peer

    def wait(role, *, timeout):
        assert root.is_dir()
        if role == "b" and cannot_reap:
            raise subprocess.TimeoutExpired("fixture-worker", timeout)
        return 0

    for role, process in handles.items():
        process.poll.return_value = None
        process.wait.side_effect = lambda *, timeout, role=role: wait(role, timeout=timeout)

    def prepare(role):
        events.append(("prepare", role))
        if role == "b" and failure_point == "wrapper":
            raise RuntimeError("fixture-startup-failed")
        peer = original_peer(role)
        peer.reader = Mock(ident=None)
        if role == "b" and failure_point == "reader":
            peer.reader.start.side_effect = RuntimeError("fixture-startup-failed")
        return peer

    def spawn(_command, *, cwd, **_kwargs):
        role = cwd.name
        events.append(("spawn", role))
        if role == "b" and failure_point == "spawn":
            raise RuntimeError("fixture-startup-failed")
        started.add(role)
        return handles[role]

    monkeypatch.setattr(pair, "_local_temp", lambda: base)
    monkeypatch.setattr(pair.tempfile, "mkdtemp", Mock(return_value=str(root)))
    monkeypatch.setattr(pair, "_Peer", prepare)
    monkeypatch.setattr(pair.subprocess, "Popen", spawn)
    with pytest.raises(RuntimeError, match="未清理测试根" if cannot_reap else "fixture-startup-failed"):
        pair._run_pair(probe=True)

    for role, process in handles.items():
        if role in started:
            process.kill.assert_called_once_with()
            process.wait.assert_called_once()
        else:
            assert process.mock_calls == []
        closed = role in started and not (role == "b" and cannot_reap)
        assert process.stdin.closed is closed and process.stdout.closed is closed
    assert started == ({"a", "b"} if failure_point == "reader" else {"a"})
    expected = [("prepare", "a"), ("spawn", "a"), ("prepare", "b")]
    if failure_point != "wrapper":
        expected.append(("spawn", "b"))
    assert events == expected
    assert root.exists() is cannot_reap
