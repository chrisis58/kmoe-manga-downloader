"""固定内部引导；只能接收本次外层管道的启动票据与协议消息。"""

import asyncio
import inspect
import os
import platform
import re
import runpy
import stat
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
NODE = REPO / "tests" / "lifecycle" / "check_pair.py"
MCP_NODE = REPO / "tests" / "mcp" / "check_pair.py"


def _fixed_node_source(value, source=NODE):
    if not isinstance(value, (str, bytes, os.PathLike)) or Path(os.fsdecode(value)) != source:
        return False
    info = source.lstat()
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        and source.resolve(strict=True) == source
    )


def _load_pair_node(*, mcp=False):
    def application_loaded():
        return any(name == "kmdr" or name.startswith("kmdr.") for name in sys.modules)

    if application_loaded():
        raise RuntimeError("加载固定节点前不应已导入应用")
    # 只执行固定源文件，不加载包初始化文件或从仓库读取字节码缓存。
    source = MCP_NODE if mcp else NODE
    node = runpy.run_path(str(source), run_name="tests.mcp.check_pair" if mcp else "tests.lifecycle.check_pair")
    run_role = node.get("run_role")
    if Path(node["__file__"]).resolve(strict=True) != source or not inspect.iscoroutinefunction(run_role) or application_loaded():
        raise RuntimeError("固定节点路径无效或加载节点时导入了应用")
    if Path(run_role.__code__.co_filename).resolve(strict=True) != source:
        raise RuntimeError("固定角色函数不是由预期源文件定义")
    return run_role


def _blocked_path(value, writable, local_roots, read_roots):
    if value is None:
        value = Path.cwd()
    if not isinstance(value, (str, bytes, os.PathLike)):
        return False  # 已打开的文件描述符及专用标准流不再按路径打开。
    path = Path(os.fsdecode(value))
    reserved = getattr(os.path, "isreserved", None)
    if (
        path.drive.startswith("\\\\")
        or (path.drive and not path.is_absolute())
        or (os.name == "nt" and (reserved(path) if reserved is not None else path.is_reserved()))
        or any(":" in part or part.endswith((" ", ".")) for part in path.parts if part not in {path.anchor, ".."})
    ):
        return True  # 不接受设备、UNC、扩展前缀、ADS 或 Win32 尾点/空格别名。
    lexical = Path(os.path.abspath(path))
    resolved = path.resolve()
    roots = local_roots if writable else (*local_roots, *read_roots)
    # 源码和依赖是只读例外，不允许从角色区通过链接借用该例外。
    allowed = next((root for root in roots if lexical.is_relative_to(root) and resolved.is_relative_to(root)), None)
    if allowed in local_roots:
        try:
            status = resolved.lstat()
        except FileNotFoundError:
            return False
        # 硬链接不会改变规范路径，不能只靠 resolve 判断隔离。
        return stat.S_ISREG(status.st_mode) and status.st_nlink != 1
    return allowed is None


def _role_guard(private, shared, read_roots, error, *, mcp=False):
    def check(value, writable):
        if _blocked_path(value, writable, (private, shared), read_roots):
            raise error("双角色验证拒绝越界文件访问")

    def audit(event, args):
        if event == "open":
            path, _, flags = args
            writable = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            if not writable and _fixed_node_source(path, MCP_NODE if mcp else NODE):
                return
            check(path, writable)
        elif event in {"os.chdir", "os.listdir", "os.scandir"}:
            check(args[0], event == "os.chdir")
        elif event in {"os.symlink", "os.link"}:
            raise error("双角色验证禁止创建链接")
        elif event in {"os.mkdir", "os.rmdir", "os.remove", "os.chmod", "os.utime", "os.rename"}:
            for value in args[: 2 if event == "os.rename" else 1]:
                check(value, True)

    return audit


def _ordinary_directory(path):
    status = path.lstat()
    return stat.S_ISDIR(status.st_mode) and not getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _startup(frame, local_temp, prefix, roles):
    private = Path.cwd()
    root = private.parent
    if private.name not in roles or root.parent != local_temp() or not re.fullmatch(re.escape(prefix) + r"[a-z0-9_]{8}", root.name):
        raise RuntimeError("工作目录不是固定角色的新建隔离目录")
    shared = root / "shared"
    directories = [root, private, shared, *(private / name for name in ("home", "downloads", "runtime", "pytest"))]
    if not all(_ordinary_directory(path) and path.resolve(strict=True) == path for path in directories):
        raise RuntimeError("固定目录不存在或经过重定向")
    if sys.platform == "linux" and (root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077):
        raise RuntimeError("隔离根必须为当前用户私有目录")

    line = frame(sys.stdin.buffer)
    if not re.fullmatch(r"[0-9]{1,10} (probe|engine|crash|mcp) [0-9a-f]{32}", line) or int(line.split()[0]) != os.getppid():
        raise RuntimeError("固定角色启动票据无效")
    marker = private / ".launch"
    status = marker.lstat()
    if (
        not stat.S_ISREG(status.st_mode)
        or getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or status.st_nlink != 1
        or status.st_size != len(line) + 1
    ):
        raise RuntimeError("启动标记不是本次测试的独立文件")
    with marker.open("rb") as stream:
        if frame(stream) != line or stream.read(1):
            raise RuntimeError("启动标记与外层管道不匹配")
    return private, shared, marker, line.split()[1]


def _setup_paths(private):
    home, runtime = private / "home", private / "runtime"
    paths = {
        "HOME": home,
        "USERPROFILE": home,
        "APPDATA": home / "roaming",
        "LOCALAPPDATA": home / "local",
        "XDG_CONFIG_HOME": home / "config",
        "XDG_CACHE_HOME": home / "cache",
        "XDG_RUNTIME_DIR": runtime,
        "TMPDIR": runtime,
        "TEMP": runtime,
        "TMP": runtime,
        "KMDR_TEST_DIR": private / "downloads",
    }
    for name in tuple(os.environ):
        if name.upper() not in {"SYSTEMROOT", "WINDIR"}:
            del os.environ[name]
    for name, path in paths.items():
        path.mkdir(exist_ok=True)
        os.environ[name] = str(path)
    os.environ["KMDR_OFFLINE_ROOT"] = str(private)
    os.environ["KMDR_TEST_LOCK_ID"] = f"{private.parent.name}-{private.name}"
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    tempfile.tempdir = str(runtime)
    os.chdir(paths["KMDR_TEST_DIR"])


def _targets(private, shared):
    home, downloads = private / "home", private / "downloads"
    if Path.cwd() != downloads or Path(os.environ["KMDR_TEST_DIR"]) != downloads or Path.home() != home:
        raise RuntimeError("角色下载目录或用户目录不匹配")
    relative = Path("..", "..", "shared", ".kmdr")
    local = home / ".kmdr"
    if relative.resolve() != shared / ".kmdr" or local.resolve() != local:
        raise RuntimeError("角色目标逸出固定配置路径")
    return relative, local


async def _probe_role(role, shared_target, private_target, receive, report, outside_sandbox):
    """无应用的设施自测：只访问本次虚构目录或模拟审计事件。"""
    private = Path(os.environ["KMDR_OFFLINE_ROOT"])
    other = private.with_name("b" if role == "a" else "a")

    def denied(action):
        try:
            action()
        except outside_sandbox:
            return
        raise RuntimeError("设施负测没有触发隔离拦截")

    if any(name == "kmdr" or name.startswith("kmdr.") for name in sys.modules):
        raise RuntimeError("自测不应导入应用")
    if platform.system() not in {"Windows", "Linux"} or Path(tempfile.gettempdir()) != private / "runtime":
        raise RuntimeError("运行目录或进程内平台探测不匹配")
    if (private / "sentinel.txt").read_bytes() != role.encode("ascii") or any(
        name.startswith("KMOE_") or name.endswith("_PROXY") for name in os.environ
    ):
        raise RuntimeError("角色启动环境未隔离")
    denied(lambda: (other / "sentinel.txt").read_bytes())
    denied(lambda: (other / "sentinel.txt").write_bytes(b"must-not-write"))
    denied(lambda: list(other.iterdir()))
    denied(lambda: (private.parent / "unexpected.txt").write_bytes(b"must-not-write"))
    denied(lambda: os.link(other / "sentinel.txt", private / "alias.txt"))
    denied(lambda: sys.audit("open", str(NODE), "w", os.O_WRONLY))
    denied(lambda: sys.audit("open", str(NODE.with_name("README.md")), "r", os.O_RDONLY))
    denied(lambda: sys.audit("socket.getaddrinfo", "probe.kmdr.invalid", 443, 0, 0, 0))
    denied(lambda: sys.audit("socket.connect", None, ("192.0.2.1", 443)))
    denied(lambda: sys.audit("subprocess.Popen", "must-not-start", (), None, None))

    # 由外层编排完整双向消息序列，但不运行应用或取得真实互斥。
    from tests.offline_pair import REPLIES

    holder, contender = ("hold", "release"), ("busy", "private", "reopen")
    order = holder + contender if role == "a" else contender + holder
    for expected in (*order, "stop"):
        if await receive() != expected:
            raise RuntimeError("自测收到非预期协议动作")
        if expected == "busy":
            if role == "b" and shared_target.exists():
                raise RuntimeError("共享测试目标起始时不应存在")
            if role == "a" and shared_target.read_bytes() != b"b":
                raise RuntimeError("第二轮未读到另一角色的虚构文件")
        elif expected == "private":
            private_target.write_bytes(role.encode("ascii"))
        elif expected == "reopen":
            with tempfile.NamedTemporaryFile(dir=shared_target.parent, delete=False) as output:
                output.write(role.encode("ascii"))
            os.replace(output.name, shared_target)
        report(REPLIES[expected])


def main():
    if sys.platform not in {"win32", "linux"} or len(sys.argv) != 1 or sys.flags.optimize or not sys.flags.isolated or not sys.flags.no_site:
        raise SystemExit("只允许固定的 Windows/Linux 隔离引导，且不得优化")
    # 不加载 .pth、sitecustomize 或用户 site；只使用同一解释器的依赖目录。
    if sys.platform == "linux":
        # venv 的 python 常为符号链接，不能跟随链接回到基础解释器。
        dependencies = Path(sys.executable).parent.parent / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    else:
        executable_dir = Path(sys.executable).resolve().parent
        prefix = executable_dir.parent if executable_dir.name.casefold() == "scripts" else executable_dir
        dependencies = prefix / "Lib" / "site-packages"
    sys.path[:0] = [str(REPO), str(REPO / "src"), str(dependencies)]

    import ssl
    from unittest.mock import patch

    from tests.offline import _guard, _guard_proactor
    from tests.offline_pair import REPLIES, ROLES, TEMP_PREFIX, _frame, _local_temp, _send
    from tests.offline_support import OutsideSandbox

    private, shared, marker, mode = _startup(_frame, _local_temp, TEMP_PREFIX, ROLES)
    _setup_paths(private)
    if mode == "mcp":
        from tests.offline_mcp_pair import REPLIES

        if os.name == "nt":
            # SDK 导入时需要 pywin32。不执行任何 .pth 文件，只加固定依赖目录。
            sys.path.extend((str(dependencies / "win32"), str(dependencies / "win32" / "lib")))

    # 离线引导已全部载入。只留下源码和依赖目录，避免 SDK 枚举发行信息时扫描仓库根。
    sys.path.remove(str(REPO))
    roots = tuple(Path(path).resolve() for path in sys.path if path and Path(path).is_absolute() and Path(path) != REPO)
    _guard(private.parent)
    sys.addaudithook(_role_guard(private, shared, roots, OutsideSandbox, mcp=mode == "mcp"))
    marker.unlink()
    # 避免 Windows Python 3.9 的 platform.uname() 派生 ver。
    if sys.platform == "win32":
        version = sys.getwindowsversion()
        platform._uname_cache = platform.uname_result(
            "Windows", "offline", str(version.major), f"{version.major}.{version.minor}.{version.build}", ""
        )
    if any(name == "kmdr" or name.startswith("kmdr.") for name in sys.modules):
        raise RuntimeError("隔离引导完成前不允许导入应用")
    relative, local = _targets(private, shared)
    role = private.name

    async def receive():
        command = await asyncio.to_thread(_frame, sys.stdin.buffer)
        if command not in REPLIES and not (mode == "crash" and role == "a" and command == "crash"):
            raise RuntimeError("禁止非固定协议动作")
        return command

    def report(token):
        if token not in REPLIES.values():
            raise RuntimeError("禁止非固定协议回复")
        _send(sys.stdout.buffer, token)

    with _guard_proactor(), patch.object(ssl.SSLContext, "load_default_certs", lambda *_args, **_kwargs: None):
        run_role = _load_pair_node(mcp=mode == "mcp")
        _send(sys.stdout.buffer, f"ready-{role}")
        if mode == "probe":
            asyncio.run(_probe_role(role, relative, local, receive, report, OutsideSandbox))
        else:
            asyncio.run(run_role(role, relative, local, receive, report, crash=mode == "crash"))


if __name__ == "__main__":
    try:
        main()
    except BaseException as exc:
        # 标准错误在私有目录中随角色回收。管道只发送类型和本引导内的行号，不带异常文本或路径。
        tb = exc.__traceback__
        line = 0
        while tb is not None:
            if tb.tb_frame.f_globals is globals() or tb.tb_frame.f_code.co_filename == str(MCP_NODE):
                line = tb.tb_lineno
            tb = tb.tb_next
        name = re.sub("[^A-Za-z]", "", type(exc).__name__)[:40]
        sys.stdout.buffer.write(f"failed-{name}-{line}\n".encode("ascii"))
        raise
