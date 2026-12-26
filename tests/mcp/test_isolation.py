"""用默认依赖即可检查隔离边界；不导入 SDK 或应用。"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import offline_mcp
from tests.offline_mcp import MCP_DIR, SDK_TEST, _ServiceTests
from tests.offline_support import OutsideSandbox


def test_sandbox():
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home" and Path.cwd() == root / "downloads"
    assert not any(key.upper().startswith(("MCP_", "UVICORN_")) or key.upper().endswith("_PROXY") for key in os.environ)


@pytest.mark.parametrize(
    "event,args",
    [
        ("socket.connect", (None, ("192.0.2.5", 443))),
        ("socket.connect", (None, ("2001:db8::1", 443, 0, 0))),
        ("socket.bind", (None, ("0.0.0.0", 8000))),
        ("socket.bind", (None, ("::", 8000))),
        ("socket.getaddrinfo", ("fixture.invalid", 443, 0, 0, 0)),
        ("socket.sendto", (None, ("192.0.2.5", 53))),
        ("socket.sendmsg", (None, ("192.0.2.5", 53))),
    ],
)
def test_external_network_denied(event, args):
    # 即使拦截失效，测试本身也不会向外发送数据。
    with pytest.raises(OutsideSandbox):
        sys.audit(event, *args)


@pytest.mark.skipif(sys.platform != "win32", reason="仅 Windows 使用重叠 I/O")
def test_windows_asyncio_denies_before_native_io():
    from asyncio.windows_events import IocpProactor

    with pytest.raises(OutsideSandbox):
        IocpProactor.connect(None, None, ("192.0.2.5", 443))
    with pytest.raises(OutsideSandbox):
        IocpProactor.sendto(None, None, b"", addr=("192.0.2.5", 53))


def test_only_extra_requires_sdk(monkeypatch):
    def missing(name):
        raise offline_mcp.PackageNotFoundError(name)

    monkeypatch.setattr(offline_mcp, "version", missing)
    offline_mcp.pytest_configure(SimpleNamespace(getoption=lambda _: False))
    with pytest.raises(pytest.UsageError, match="MCP SDK"):
        offline_mcp.pytest_configure(SimpleNamespace(getoption=lambda _: True))


def test_extra_needs_actual_service_nodes():
    checks = _ServiceTests()
    config = SimpleNamespace(args=[str(MCP_DIR)], option=SimpleNamespace(collectonly=False))
    items = [SimpleNamespace(path=path, nodeid=path.name) for path in (Path(__file__), SDK_TEST)]
    session = SimpleNamespace(config=config, items=items, testsfailed=0)
    with pytest.raises(pytest.UsageError, match="未收集"):
        checks.pytest_collection_finish(session)

    service = SimpleNamespace(path=MCP_DIR / "test_service.py", nodeid="test_service")
    items.append(service)
    checks.pytest_collection_finish(session)
    checks.pytest_runtest_logreport(SimpleNamespace(nodeid=SDK_TEST.name, when="call", passed=True))
    checks.pytest_runtest_logreport(SimpleNamespace(nodeid=service.nodeid, when="setup", passed=True))
    with pytest.raises(pytest.exit.Exception, match="没有实际通过"):
        checks.pytest_sessionfinish(session, pytest.ExitCode.OK)
    checks.pytest_runtest_logreport(SimpleNamespace(nodeid=service.nodeid, when="call", passed=True))
    checks.pytest_sessionfinish(session, pytest.ExitCode.OK)
