"""以独立解释器运行：缺少服务条件时不能访问配置、生成令牌或打开端口。"""

import os
import secrets
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest


def test_cold_mcp_entry(monkeypatch, capsys):
    assert "kmdr" not in sys.modules and "mcp" not in sys.modules
    config = Path.home() / ".kmdr"
    assert not config.exists()
    events = []

    def watch(event, args):
        if event in {"socket.bind", "socket.connect", "socket.getaddrinfo"}:
            events.append(event)
        if event == "open" and isinstance(args[0], (str, bytes)) and Path(os.fsdecode(args[0])).name in {".kmdr", ".kmdr.lock"}:
            events.append(event)

    sys.addaudithook(watch)
    from kmdr.main import entry_point

    assert "kmdr.frontend" not in sys.modules
    monkeypatch.setattr(secrets, "token_urlsafe", lambda *a: pytest.fail("不应生成服务令牌"))
    monkeypatch.setattr(sys, "argv", ["kmdr", "mcp", "serve", "--help"])
    with pytest.raises(SystemExit) as help_exit:
        entry_point()
    assert help_exit.value.code == 0 and "--port" in capsys.readouterr().out
    assert "mcp" not in sys.modules

    with monkeypatch.context() as patch:
        # 默认安装直接验证缺包；装有 extra 时模拟分发元数据有效但 SDK 不可导入。
        if find_spec("mcp") is not None:
            patch.setitem(sys.modules, "mcp", None)
        patch.setattr(sys, "argv", ["kmdr", "mcp", "serve"])
        with pytest.raises(SystemExit) as failure:
            entry_point()
    out, err = capsys.readouterr()
    reason = "当前 Python 版本" if sys.version_info < (3, 11) else "依赖 mcp"
    assert failure.value.code and not out and reason in err and 'pip install "kmoe-manga-downloader[mcp]"' in err
    assert not any(name in sys.modules for name in ("kmdr.engine", "kmdr.frontend.terminal", "kmdr.frontend.mcp.http.server", "rich"))

    monkeypatch.setattr(sys, "argv", ["kmdr", "--help"])
    with pytest.raises(SystemExit) as help_exit:
        entry_point()
    assert help_exit.value.code == 0 and "kmdr mcp" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["kmdr", "version"])
    entry_point()
    assert capsys.readouterr().out and not events and not config.exists()

    # 正常进入引擎也无需服务组件；沙箱内没有已登录的账号。
    monkeypatch.setattr(sys, "argv", ["kmdr", "status"])
    with pytest.raises(SystemExit) as missing_login:
        entry_point()
    assert missing_login.value.code == 21
    assert not any(name in sys.modules for name in ("mcp", "pydantic", "uvicorn", "kmdr.frontend.mcp.http.server"))
