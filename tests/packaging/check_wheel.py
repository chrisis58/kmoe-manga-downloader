"""随安装产物业务测试执行，独立协议与无终端示例应另启解释器。"""

import sys


def test_installed_console_entry_and_version(wheel_distribution, monkeypatch, capsys):
    # 不起子进程，直接解析安装后的 console_scripts 并调用与命令行相同的入口。
    (script,) = (ep for ep in wheel_distribution.entry_points if ep.group == "console_scripts" and ep.name == "kmdr")
    assert script.value == "kmdr.main:entry_point"
    monkeypatch.setattr(sys, "argv", ["kmdr", "version"])
    script.load()()
    assert capsys.readouterr() == (wheel_distribution.version + "\n", "")
