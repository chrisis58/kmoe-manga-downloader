"""Windows/Linux 独占专项：python -B -m tests.offline_pair（不接受参数）。"""

import ctypes
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROLES = ("a", "b")
REPLIES = {"hold": "held", "busy": "busy", "private": "private-ok", "release": "released", "reopen": "reopened", "stop": "stopped"}
WORKER = Path(__file__).resolve().with_name("_offline_pair_worker.py")
TEMP_PREFIX = "kmdr-offline-pair-"
FRAME_LIMIT = 96
STEP_TIMEOUT = 10
PAIR_TIMEOUT = 60
CLEANUP_TIMEOUT = 5
CRASH_EXIT = 86


class PairError(RuntimeError):
    """设施失败不是引擎锁证据。"""


class _ProtocolEOF(PairError):
    """正常关闭的流与格式错误必须区分。"""


def _require_entry():
    if sys.platform not in {"win32", "linux"} or len(sys.argv) != 1 or sys.flags.optimize:
        raise SystemExit("仅允许在 Windows 或 Linux 无参数、非优化模式启动固定双角色验证")


def _session_temp(base, candidate):
    # 有些 Windows 会话只能写入本地 Temp 的一级子目录。绝不跟随重解析点，
    # 也不把外部 TEMP、深层目录或路径别名当作隔离区。测试根仍须独占新建。
    path = Path(candidate)
    if path.parent != base or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", path.name):
        return base
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or path.resolve(strict=True) != path
    ):
        raise PairError("会话临时目录不是普通本地目录")
    return path


def _local_temp():
    # 系统目录为唯一锚点，不接受命令行路径。
    if sys.platform == "linux":
        base = Path("/tmp")
        if base.resolve(strict=True) != base or not base.is_dir() or not base.stat().st_mode & 0o1000:
            raise PairError("需要未重定向且带粘滞位的系统临时目录")
        return base
    local_appdata = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("f1b32785-6fba-4fcf-9d55-7b8e7f157091").bytes_le)
    shell = ctypes.WinDLL("shell32")
    free = ctypes.WinDLL("ole32").CoTaskMemFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    known = shell.SHGetKnownFolderPath
    known.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    known.restype = ctypes.c_long
    buffer = ctypes.c_wchar_p()
    try:
        if known(ctypes.byref(local_appdata), 0, None, ctypes.byref(buffer)) != 0 or not buffer.value:
            raise PairError("无法定位系统当前用户的本地临时目录")
        base = Path(buffer.value) / "Temp"
        if base.resolve(strict=True) != base or not base.is_dir():
            raise PairError("系统本地临时目录不存在或经过重定向")
        return _session_temp(base, os.environ.get("TEMP", ""))
    finally:
        if buffer:
            free(ctypes.cast(buffer, ctypes.c_void_p))


def _frame(stream):
    line = stream.readline(FRAME_LIMIT + 1)
    if not line:
        raise _ProtocolEOF("协议流已关闭")
    if len(line) > FRAME_LIMIT or not line.endswith(b"\n"):
        raise PairError("协议消息不完整或超长")
    try:
        return line[:-1].decode("ascii")
    except UnicodeDecodeError:
        raise PairError("协议只允许固定 ASCII 消息") from None


def _send(stream, message):
    try:
        stream.write(message.encode("ascii") + b"\n")
        stream.flush()
    except OSError:
        raise PairError("协议写入失败") from None


def _remaining(deadline, limit=STEP_TIMEOUT):
    seconds = min(limit, deadline - time.monotonic())
    if seconds <= 0:
        raise PairError("双角色验证超时")
    return seconds


class _Peer:
    def __init__(self, role):
        self.role = role
        self.process = None
        self.messages = queue.Queue(maxsize=32)
        self.reader = threading.Thread(target=self._read, daemon=True)

    def _read(self):
        try:
            while True:
                self.messages.put_nowait(_frame(self.process.stdout))
        except _ProtocolEOF:
            final = None
        except (PairError, OSError, queue.Full):
            final = "invalid-frame"
        # EOF 时用哨兵唤醒等待；如果队列已满，消费端会先发现意外消息。
        try:
            self.messages.put_nowait(final)
        except queue.Full:
            pass

    def expect(self, expected, deadline):
        try:
            actual = self.messages.get(timeout=_remaining(deadline))
        except queue.Empty:
            raise PairError(f"角色 {self.role} 未按时回报 {expected}") from None
        if actual and re.fullmatch(r"failed-[A-Za-z]{1,40}-[0-9]{1,5}", actual):
            raise PairError(f"角色 {self.role} 在 {expected} 前失败：{actual}")
        if actual != expected:
            raise PairError(f"角色 {self.role} 未按协议回报 {expected}")


def _launch(root, role, mode, peers):
    private = root / role
    ticket = f"{os.getpid()} {mode} {uuid.uuid4().hex}"
    with (private / ".launch").open("xb") as marker:
        marker.write(ticket.encode("ascii") + b"\n")
    # 新进程仅继承固定管道/日志；无 PATH、凭证、代理、PYTHON* 或锁句柄。
    env = {name: os.environ[name] for name in ("SystemRoot", "WINDIR") if name in os.environ}
    executable = sys.executable
    if sys.platform == "win32":
        # 子进程仍会独立从已知文件夹验证该路径，然后切换到各自的私有运行目录。
        env["TEMP"] = str(root.parent)
        if sys.prefix != sys.base_prefix:
            # Windows venv 启动器本身会成为父进程。直接运行同一基础解释器，
            # 保留虚拟环境入口路径，让票据核对和超时回收始终针对真实子进程。
            executable = sys._base_executable
            env["__PYVENV_LAUNCHER__"] = sys.executable
    # 包装和登记先于启动；Popen 成功立即填入句柄，线程失败也走统一回收。
    peer = _Peer(role)
    peers.append(peer)
    with (private / "worker.log").open("xb") as error_log:
        peer.process = subprocess.Popen(
            [executable, "-I", "-S", "-B", "-u", str(WORKER)],
            cwd=private,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=error_log,
            close_fds=True,
            shell=False,
        )
    peer.reader.start()
    _send(peer.process.stdin, ticket)
    return peer


def _scenario(a, b, deadline, *, crash=False):
    def step(peer, command):
        _send(peer.process.stdin, command)
        peer.expect(REPLIES[command], deadline)

    for holder, contender in ((a, b), (b, a)):
        step(holder, "hold")
        step(contender, "busy")
        step(contender, "private")
        if crash:
            # 单独的一对角色。只接受持锁角色在固定协议位置主动异常退出。
            _send(holder.process.stdin, "crash")
            if holder.process.wait(timeout=_remaining(deadline)) != CRASH_EXIT:
                raise PairError("持锁进程未按预期异常退出")
            step(contender, "reopen")
            step(contender, "stop")
            return
        step(holder, "release")
        if holder.process.poll() is not None:
            raise PairError("原持有进程必须在重新取得锁时仍存活")
        step(contender, "reopen")
        if holder.process.poll() is not None:
            raise PairError("不能用原持有进程退出代替正常释放")
    for peer in (a, b):
        step(peer, "stop")


def _reap(peers):
    # 只用本次 Popen 句柄，绝不按 PID 查找或终止其他进程。
    started = [peer for peer in peers if peer.process is not None]
    for peer in started:
        if peer.process.poll() is None:
            try:
                peer.process.kill()
            except OSError:
                pass  # 仍须 wait 确认，不能推断已经退出。
    limit = time.monotonic() + CLEANUP_TIMEOUT
    exited = []
    for peer in started:
        try:
            peer.process.wait(timeout=max(0, limit - time.monotonic()))
        except subprocess.TimeoutExpired:
            continue
        exited.append(peer)
    for peer in exited:
        if peer.reader.ident is not None:
            peer.reader.join(timeout=max(0, limit - time.monotonic()))
        peer.process.stdin.close()
        peer.process.stdout.close()
    return len(exited) == len(started)


def _run_pair(*, probe=False, crash=False, mcp=False):
    if sum((probe, crash, mcp)) > 1:
        raise PairError("双角色验证模式不能混用")
    base = _local_temp()
    root = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=base))
    if root.resolve(strict=True) != root or root.parent != base:
        raise PairError("新建测试根不是预期的私有路径，不启动角色")
    peers = []
    try:
        (root / "shared").mkdir(mode=0o700)
        for role in ROLES:
            private = root / role
            for name in ("home", "downloads", "runtime", "pytest"):
                (private / name).mkdir(parents=True)
            (private / "sentinel.txt").write_bytes(role.encode("ascii"))
        deadline = time.monotonic() + PAIR_TIMEOUT
        mode = "probe" if probe else "crash" if crash else "mcp" if mcp else "engine"
        a, b = (_launch(root, role, mode, peers) for role in ROLES)
        for peer in (a, b):
            peer.expect(f"ready-{peer.role}", deadline)
        if mcp:
            from tests.offline_mcp_pair import scenario

            scenario(a, b, deadline)
        else:
            _scenario(a, b, deadline, crash=crash)
        for peer in (a, b):
            expected = CRASH_EXIT if crash and peer is a else 0
            if peer.process.wait(timeout=_remaining(deadline)) != expected:
                raise PairError(f"角色 {peer.role} 退出状态不符")
            peer.expect(None, deadline)
            if (root / peer.role / "sentinel.txt").read_bytes() != peer.role.encode("ascii"):
                raise PairError("角色私有哨兵被改写")
        if probe and (root / "shared" / ".kmdr").read_bytes() != b"a":
            raise PairError("模拟共享目标未由两个角色依次写回")
    except subprocess.TimeoutExpired:
        raise PairError("等待子进程退出超时") from None
    finally:
        if not _reap(peers):
            raise PairError(f"未确认两个子进程均已退出；未清理测试根 {root.name}")
        if root.parent != base or not root.name.startswith(TEMP_PREFIX) or root.resolve(strict=True) != root:
            raise PairError("测试根已不是本次创建的原路径，停止清理")
        shutil.rmtree(root)


def main():
    _require_entry()
    if not WORKER.with_name("lifecycle").joinpath("check_pair.py").is_file():
        raise SystemExit("固定生命周期节点未就绪，不启动验证")
    _run_pair()
    print("同会话双向竞争和正常释放验证通过")
    _run_pair(crash=True)
    print("持锁进程异常终止、另一进程取得独占并写回重开验证通过")


if __name__ == "__main__":
    main()
