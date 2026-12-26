"""从仓库根目录运行：python -m tests.offline [--mcp] [pytest 参数]。不启动真实站点测试。"""

import io
import os
import platform
import ssl
import subprocess
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from tests.offline_support import OutsideSandbox

REPO = Path(__file__).resolve().parents[1]
BASELINE = "b91410cafc8dd7e6beb7ef3352d3f940337d4d94"
HISTORY = {
    "v1.0.0": "2b9d303a05e900b7bf30e824b22a6997cb94d128",
    "v1.2.0": "89d9e2c24db5e6468e075f451162499d171aa153",
    "v1.2.5": "d3b720692d0b50d94afc15947867318a302de518",
    "v1.3.0": "18b20f19a085769ad8260a943e4b9cab9cac79b9",
}


def _guard(root):
    """禁止外部网络、进程与沙箱外写入；允许 asyncio 使用回环 socketpair。"""
    scope = os.path.normcase(os.fspath(root))
    active = True

    def check_path(path, must_be_local=False):
        if not isinstance(path, (str, bytes, os.PathLike)):
            return
        absolute = os.path.normcase(os.path.realpath(os.fsdecode(path)))
        leaf = os.path.basename(absolute)
        application_state = leaf in {".kmdr", ".kmdr.lock"} or (leaf.startswith("kmdr_") and leaf.endswith(".log"))
        if (must_be_local or application_state) and absolute != scope and not absolute.startswith(scope + os.sep):
            raise OutsideSandbox("离线验证拒绝沙箱外的应用文件访问")

    def guard(event, args):
        if not active:
            return
        if event == "open":
            path, _, flags = args
            check_path(path, bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)))
        elif event in {"os.mkdir", "os.rmdir", "os.remove", "os.chmod", "os.utime", "os.symlink", "os.link"}:
            check_path(args[0], True)
            if event in {"os.symlink", "os.link"}:
                check_path(args[1], True)
        elif event == "os.rename":
            check_path(args[0], True)
            check_path(args[1], True)
        elif event in {"subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.posix_spawn"}:
            raise OutsideSandbox("离线验证拒绝启动外部进程")
        elif event == "socket.connect":
            address = args[1]
            if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1"}:
                raise OutsideSandbox("离线验证拒绝外部连接")
        elif event == "socket.bind":
            address = args[1]
            if isinstance(address, tuple) and address[0] not in {"127.0.0.1", "::1"}:
                raise OutsideSandbox("离线验证只允许绑定回环地址")
        elif event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto", "socket.sendmsg"}:
            address = args[-1] if event in {"socket.sendto", "socket.sendmsg"} else args[0]
            host = address[0] if isinstance(address, tuple) else address
            if host not in {None, "127.0.0.1", "::1"}:
                raise OutsideSandbox("离线验证拒绝外部 DNS 或数据包")

    sys.addaudithook(guard)

    def finish():
        nonlocal active
        active = False

    return finish


@contextmanager
def _guard_proactor():
    """Windows 默认事件循环直接调用重叠 I/O，不经过 socket 的审计事件。"""
    if sys.platform != "win32":
        yield
        return

    from asyncio.windows_events import IocpProactor

    connect, sendto = IocpProactor.connect, IocpProactor.sendto

    def guarded_connect(self, conn, address):
        sys.audit("socket.connect", conn, address)
        return connect(self, conn, address)

    def guarded_sendto(self, conn, buf, flags=0, addr=None):
        sys.audit("socket.sendto", conn, addr)
        return sendto(self, conn, buf, flags, addr)

    with patch.object(IocpProactor, "connect", guarded_connect), patch.object(IocpProactor, "sendto", guarded_sendto):
        yield


def _run(root, arguments):
    if any(name == "kmdr" or name.startswith("kmdr.") for name in sys.modules):
        raise RuntimeError("隔离启动前不应已导入 kmdr")

    paths = {
        "HOME": root / "home",
        "USERPROFILE": root / "home",
        "APPDATA": root / "home" / "roaming",
        "LOCALAPPDATA": root / "home" / "local",
        "XDG_CONFIG_HOME": root / "home" / "config",
        "XDG_CACHE_HOME": root / "home" / "cache",
        "XDG_RUNTIME_DIR": root / "runtime",
        "TMPDIR": root / "runtime",
        "TEMP": root / "runtime",
        "TMP": root / "runtime",
        "KMDR_TEST_DIR": root / "downloads",
    }
    for name in tuple(os.environ):
        key = name.upper()
        if key.startswith(("KMOE_", "KMDR_", "PYTEST_", "MCP_", "UVICORN_")) or key.endswith("_PROXY") or key in {"HOMEDRIVE", "HOMEPATH"}:
            del os.environ[name]
    for name, path in paths.items():
        # POSIX 上确保隔离用户目录满足私有配置要求，不依赖调用者 umask。
        path.mkdir(mode=0o700 if os.name == "posix" else 0o777, parents=True, exist_ok=True)
        os.environ[name] = str(path)

    os.environ["KMDR_TEST_LOCK_ID"] = root.name
    os.environ["KMDR_OFFLINE_ROOT"] = str(root)
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    tempfile.tempdir = str(paths["TMPDIR"])
    sys.dont_write_bytecode = True
    os.chdir(paths["KMDR_TEST_DIR"])
    # Windows 上 Python 3.9 的平台查询可能启动 `ver`；在清除凭证后预热缓存，
    # 让 aiohttp 导入不再触发系统查询，也不为应用开放任何进程权限。
    platform.uname()
    source_options = []
    revision = None
    if arguments and arguments[0] == "--baseline":
        revision, commit = "b91410c", BASELINE
        arguments = arguments[1:] or ["-q", "tests"]
    elif arguments and arguments[0] == "--history":
        if len(arguments) < 3 or arguments[1] not in HISTORY:
            raise ValueError("--history 需要受支持的历史标签和明确的测试路径")
        revision = arguments[1]
        commit = HISTORY[revision]
        arguments = arguments[2:]
    if revision is not None:
        archive = subprocess.check_output(["git", "archive", "--format=zip", commit, "src"], cwd=REPO)
        source = root / "baseline"
        with zipfile.ZipFile(io.BytesIO(archive)) as snapshot:
            snapshot.extractall(source)
        baseline_src = source / "src"
        os.environ["KMDR_BASELINE_SOURCE"] = str(baseline_src)
        os.environ["KMDR_BASELINE_REVISION"] = revision
        sys.path.insert(0, str(baseline_src))
        source_options = ["-o", "pythonpath="]
    finish = _guard(root)
    try:
        import pytest

        # 切换 CWD 后仍可从原仓库选择具体用例，产物和默认下载位置留在沙箱。
        arguments = [str(REPO / arg) if arg == "tests" or arg.startswith(("tests/", "tests\\")) else arg for arg in arguments]
        # 不读取系统证书库。TLS 验证仍开启，但离线解释器没有默认信任根；替身不握手。
        with _guard_proactor(), patch.object(ssl.SSLContext, "load_default_certs", lambda *_args, **_kwargs: None):
            return pytest.main(
                [
                    "-c",
                    str(REPO / "pyproject.toml"),
                    "-p",
                    "no:cacheprovider",
                    "-p",
                    "tests.offline_mcp",
                    "--basetemp",
                    str(root / "pytest"),
                    "-o",
                    f"log_file={root / 'pytest.log'}",
                    *source_options,
                    *arguments,
                ]
            )
    finally:
        finish()


def main():
    initial_cwd = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="kmdr-offline-") as directory:
        try:
            return _run(Path(directory).resolve(), sys.argv[1:] or ["-q", "tests"])
        finally:
            os.chdir(initial_cwd)


if __name__ == "__main__":
    sys.exit(main())
