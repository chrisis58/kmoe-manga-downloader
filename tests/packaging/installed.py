"""仅由 tests.offline -p tests.packaging.installed 加载，不提前导入被测应用。"""

import os
import sys
import sysconfig
from importlib.metadata import distribution
from pathlib import Path

import pytest

SITE_PACKAGES = Path(sysconfig.get_path("purelib")).resolve()


def pytest_configure(config):
    # 收集前就拒绝在源码目录、普通解释器或保留源码注入的解释器中运行产物验收。
    root = Path(__file__).resolve().parents[2]
    prefix = Path(sys.prefix).resolve()
    if not os.environ.get("KMDR_OFFLINE_ROOT") or "KMDR_BASELINE_SOURCE" in os.environ or not __debug__:
        raise pytest.UsageError("安装产物须由非优化模式的 tests.offline 启动，不能使用历史对照。")
    if prefix == Path(sys.base_prefix).resolve() or not SITE_PACKAGES.is_relative_to(prefix) or SITE_PACKAGES.name != "site-packages":
        raise pytest.UsageError("请在独立 venv 中安装 wheel 后验证。")
    if config.getini("pythonpath") or os.environ.get("PYTHONPATH") or (root / "src").exists():
        raise pytest.UsageError("请在源码树外复制测试材料，清除 PYTHONPATH 并传入 -o pythonpath=。")


@pytest.fixture(scope="session", autouse=True)
def wheel_distribution(pytestconfig):
    """只查发行包元数据；待协议或无终端测试自行导入后再逐一验证实际模块。"""
    dist = distribution("kmoe-manga-downloader")
    packages = {"kmdr": dist}
    if pytestconfig.getoption("--mcp"):
        packages["mcp"] = distribution("mcp")
    records = {}
    for package, installed in packages.items():
        assert Path(installed.locate_file("")).resolve() == SITE_PACKAGES
        records[package] = {Path(installed.locate_file(item)).resolve() for item in installed.files or () if item.parts[0] == package}
        assert SITE_PACKAGES / package / "__init__.py" in records[package], "安装记录缺少包文件，不能用 editable 安装代替 wheel"
    yield dist
    assert packages.keys() <= sys.modules.keys()
    for name, module in sys.modules.copy().items():
        package = name.partition(".")[0]
        if package not in records:
            continue
        assert getattr(module, "__file__", None), name
        actual = Path(module.__file__).resolve()
        assert actual.is_relative_to(SITE_PACKAGES / package) and actual in records[package], (name, actual)
