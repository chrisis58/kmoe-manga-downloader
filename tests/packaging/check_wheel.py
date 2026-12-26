"""随安装产物业务测试执行，独立协议与无终端示例应另启解释器。"""

import sys
from importlib.util import find_spec

from packaging.requirements import Requirement


def test_installed_service_extra(wheel_distribution, pytestconfig):
    """检查安装后的声明和实际解析结果，低版本也应保留带条件的 extra。"""
    assert "mcp" in wheel_distribution.metadata.get_all("Provides-Extra", [])
    dependencies = [Requirement(requirement) for requirement in wheel_distribution.requires or ()]
    for package in ("mcp", "pydantic", "uvicorn"):
        (dependency,) = (item for item in dependencies if item.name == package)
        assert dependency.marker and not dependency.marker.evaluate({"extra": ""})
        supported = (3, 11) <= sys.version_info[:2] < (3, 15)
        assert dependency.marker.evaluate({"extra": "mcp"}) == supported
        assert (find_spec(package) is not None) == pytestconfig.getoption("--mcp")


def test_installed_console_entry_and_version(wheel_distribution, monkeypatch, capsys):
    # 不起子进程，直接解析安装后的 console_scripts 并调用与命令行相同的入口。
    (script,) = (ep for ep in wheel_distribution.entry_points if ep.group == "console_scripts" and ep.name == "kmdr")
    assert script.value == "kmdr.main:entry_point"
    monkeypatch.setattr(sys, "argv", ["kmdr", "version"])
    script.load()()
    assert capsys.readouterr() == (wheel_distribution.version + "\n", "")
