"""仅由 tests.offline 加载；不在测试收集前导入应用或 SDK。"""

import sys
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet

MCP_DIR = Path(__file__).resolve().parent / "mcp"
SDK_TEST = MCP_DIR / "test_sdk.py"


def pytest_addoption(parser):
    parser.addoption("--mcp", action="store_true", help="要求可选依赖和 MCP 服务测试，不允许静默跳过")


def pytest_configure(config):
    if not config.getoption("--mcp"):
        return
    # 仅检查安装元数据和顶层模块；同名测试目录或旧版 SDK 不能满足条件。
    try:
        supported = version("mcp") in SpecifierSet(">=2.4.1,<3")
    except PackageNotFoundError:
        supported = False
    if not (3, 11) <= sys.version_info[:2] < (3, 15) or not supported or any(find_spec(name) is None for name in ("mcp", "pydantic", "uvicorn")):
        raise pytest.UsageError("--mcp 需要 Python 3.11 至 3.14 和 MCP SDK，请先安装 kmoe-manga-downloader[mcp]")
    config.pluginmanager.register(_ServiceTests())


class _ServiceTests:
    def __init__(self):
        self.selected = set()
        self.passed = False

    def pytest_collection_finish(self, session):
        if session.testsfailed:
            return  # 保留原始收集错误。
        # 只有单独点名的 SDK 冒烟可以独立运行；不能拿它替代实际应用服务。
        args = session.config.args
        smoke = len(args) == 1 and Path(args[0].split("::")[0]).resolve() == SDK_TEST
        for item in session.items:
            if item.path.is_relative_to(MCP_DIR) and item.path.name != "test_isolation.py" and (smoke or item.path != SDK_TEST):
                self.selected.add(item.nodeid)
        if not self.selected:
            raise pytest.UsageError("--mcp 未收集到 MCP 服务用例，请检查测试路径和筛选条件")

    def pytest_runtest_logreport(self, report):
        if report.nodeid in self.selected and report.when == "call" and report.passed:
            self.passed = True

    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus == pytest.ExitCode.OK and not session.config.option.collectonly and not self.passed:
            pytest.exit("--mcp 没有实际通过的 MCP 服务用例", returncode=pytest.ExitCode.TESTS_FAILED)
