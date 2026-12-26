"""使用临时私有目录及虚构令牌，通过实际命令入口和引擎核对本机展示。"""

import asyncio
import json
import os
import secrets
import sys
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from kmdr.engine import BusinessError, KmdrEngine, ServiceCredentials
from kmdr.frontend.mcp.local.token import acquire_token
from kmdr.main import entry_point

FIRST, NEXT = "A" * 43, "B" * 43


@pytest.fixture
def config(tmp_path, private_config, monkeypatch):
    if os.name != "nt":
        tmp_path.chmod(0o700)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert Path.home() == tmp_path
    monkeypatch.setitem(sys.modules, "mcp", None)
    monkeypatch.setattr(secrets, "token_urlsafe", Mock(side_effect=[FIRST, NEXT]))
    return tmp_path / ".kmdr"


def _terminal(monkeypatch, *, stdin=True, stdout=True):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout)


def _command(action):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["kmdr", "mcp", "token", action])
        try:
            entry_point()
        except SystemExit as error:
            return error.code
        return 0


async def _start():
    async with KmdrEngine() as engine:
        return await acquire_token(engine)


def test_initial_display_restart_and_rotation_without_sdk(config, monkeypatch, capsys):
    _terminal(monkeypatch)
    assert asyncio.run(_start()).value == FIRST
    out, err = capsys.readouterr()
    assert out.count(FIRST) == 1 and not err
    assert asyncio.run(_start()).value == FIRST
    assert capsys.readouterr() == ("", "")
    secrets.token_urlsafe.assert_called_once_with(32)
    assert _command("show") == 0
    assert FIRST in capsys.readouterr().out

    assert _command("reset") == 0
    out, err = capsys.readouterr()
    assert "更新" in out and "客户端" in out and FIRST not in out and NEXT not in out and not err
    assert _command("show") == 0
    out, err = capsys.readouterr()
    assert NEXT in out and FIRST not in out and not err
    assert asyncio.run(_start()).value == NEXT
    assert capsys.readouterr() == ("", "")
    assert secrets.token_urlsafe.call_args_list == [call(32), call(32)]


@pytest.mark.parametrize(("stdin", "stdout"), [(True, False), (False, True), (False, False)])
def test_redirected_never_displays_token(config, monkeypatch, capsys, stdin, stdout):
    _terminal(monkeypatch, stdin=stdin, stdout=stdout)
    assert asyncio.run(_start()).value == FIRST
    out, err = capsys.readouterr()
    assert not out and "停服" in err and "kmdr mcp token show" in err and FIRST not in err
    assert _command("show") == 43
    out, err = capsys.readouterr()
    assert not out and "交互终端" in err and FIRST not in err
    _terminal(monkeypatch)
    assert _command("show") == 0
    assert FIRST in capsys.readouterr().out
    _terminal(monkeypatch, stdin=stdin, stdout=stdout)
    assert _command("reset") == 0
    out, err = capsys.readouterr()
    assert "更新" in out and FIRST not in out and NEXT not in out and not err


def test_show_missing_never_creates_token(config, monkeypatch, capsys):
    _terminal(monkeypatch)
    assert _command("show") == 42
    out, err = capsys.readouterr()
    assert not out and "尚未设置" in err
    assert not config.exists() or "mcp" not in json.loads(config.read_bytes())
    secrets.token_urlsafe.assert_not_called()


def test_damaged_token_requires_explicit_reset(config, monkeypatch, capsys):
    _terminal(monkeypatch)
    config.write_bytes(b'{"mcp":{"access_token":"fixture-secret"}}')
    if os.name != "nt":
        config.chmod(0o600)
    with pytest.raises(BusinessError) as failure:
        asyncio.run(_start())
    assert failure.value.code == 11
    assert _command("show") == 11
    out, err = capsys.readouterr()
    assert not out and "kmdr mcp token reset" in err and "fixture-secret" not in err
    secrets.token_urlsafe.assert_not_called()
    assert _command("reset") == 0
    out, err = capsys.readouterr()
    assert FIRST not in out and "fixture-secret" not in out and not err
    assert asyncio.run(_start()).value == FIRST
    assert capsys.readouterr() == ("", "")


def test_busy_before_read_generate_or_display(config, monkeypatch, capsys):
    async def exercise():
        async with KmdrEngine():
            for action in ("show", "reset"):
                assert await asyncio.wait_for(asyncio.to_thread(_command, action), timeout=3) == 14
                out, err = capsys.readouterr()
                assert not out and "停服" in err and "14" in err

    _terminal(monkeypatch, stdout=False)
    monkeypatch.setattr(ServiceCredentials, "read", lambda *a: pytest.fail("占用时不得读取令牌"))
    asyncio.run(exercise())
    assert not config.exists()
    secrets.token_urlsafe.assert_not_called()


def test_save_failure_never_publishes_or_reports_success(config, monkeypatch, capsys):
    _terminal(monkeypatch)
    config.write_bytes(b"{}")
    if os.name != "nt":
        config.chmod(0o600)
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", Mock(side_effect=OSError("fixture-secret")))
        with pytest.raises(BusinessError) as failure:
            asyncio.run(_start())
        assert failure.value.code == 11 and config.read_bytes() == b"{}"
    assert capsys.readouterr() == ("", "")

    monkeypatch.setattr(secrets, "token_urlsafe", Mock(side_effect=[FIRST, NEXT]))
    assert asyncio.run(_start()).value == FIRST
    capsys.readouterr()
    previous = config.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", Mock(side_effect=OSError("fixture-secret")))
        assert _command("reset") == 11
    out, err = capsys.readouterr()
    assert not out and "失败" in err and not any(value in err for value in (FIRST, NEXT, "fixture-secret", "已重置"))
    assert config.read_bytes() == previous
    assert _command("show") == 0
    assert FIRST in capsys.readouterr().out
