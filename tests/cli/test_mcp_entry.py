"""统一入口的路由、参数及无配置帮助。"""

import asyncio
import sys
from importlib import metadata
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kmdr import __version__
from kmdr.engine import KmdrEngine
from kmdr.frontend.mcp.local.cli import argument_parser
from kmdr.frontend.terminal import cli as terminal
from kmdr.frontend.terminal import commands
from kmdr.main import entry_point


def test_terminal_keyword_and_alias(monkeypatch):
    run = AsyncMock(return_value=0)
    monkeypatch.setattr(commands, "run", run)
    monkeypatch.setattr(sys, "argv", ["kmdr", "search", "mcp"])
    entry_point()
    args = run.await_args.args[0]
    assert (args.command, args.keyword) == ("search", "mcp")
    monkeypatch.setattr(sys, "argv", ["kmdr", "profile", "use", "mcp"])
    entry_point()
    args = run.await_args.args[0]
    assert (args.command, args.pool_command, args.username) == ("profile", "use", "mcp")


@pytest.mark.parametrize(
    "argv", [["progress", "mcp"], ["download", "--background"], ["--mode", "toolcall", "search", "mcp"], ["--fast-auth", "mcp", "serve"]]
)
def test_removed_commands_and_terminal_prefix_rejected(argv, monkeypatch, isolated_config):
    monkeypatch.setattr(sys, "argv", ["kmdr", *argv])
    with pytest.raises(SystemExit) as failure:
        entry_point()
    assert failure.value.code == 2 and not isolated_config.exists()


def test_help_and_version_with_occupied_config(monkeypatch, isolated_config, capsys):
    async def exercise():
        async with KmdrEngine():
            monkeypatch.setattr(sys, "argv", ["kmdr", "version"])
            entry_point()
            assert __version__ in capsys.readouterr().out
            for argv, expected in (
                (["--help"], "kmdr mcp"),
                (["mcp", "--help"], "serve"),
                (["mcp", "serve", "--help"], "--allow-file-origin"),
                (["mcp", "token", "--help"], "reset"),
                (["mcp", "token", "show", "--help"], "show"),
                (["mcp", "token", "reset", "--help"], "reset"),
            ):
                monkeypatch.setattr(sys, "argv", ["kmdr", *argv])
                with pytest.raises(SystemExit) as help_exit:
                    entry_point()
                assert help_exit.value.code == 0 and expected in capsys.readouterr().out

    asyncio.run(exercise())
    assert not isolated_config.exists()


def test_serve_arguments():
    parser = argument_parser()
    defaults = parser.parse_args(["serve"])
    assert (defaults.host, defaults.port, defaults.dest) == ("127.0.0.1", 8000, None)
    assert defaults.allow_host == defaults.allow_origin == defaults.allow_file_origin == []
    argv = ["serve", "--host", "::1", "--port", "8080", "--dest", "books"]
    for host in ("one.invalid", "two.invalid"):
        argv.extend(["--allow-host", host, "--allow-origin", f"https://{host}", "--allow-file-origin", f"https://cdn.{host}"])
    args = parser.parse_args(argv)
    assert (args.host, args.port, args.dest) == ("::1", 8080, "books")
    assert args.allow_host == ["one.invalid", "two.invalid"]
    assert args.allow_origin == ["https://one.invalid", "https://two.invalid"]
    assert args.allow_file_origin == ["https://cdn.one.invalid", "https://cdn.two.invalid"]
    assert parser.parse_args(["serve"]) == defaults


@pytest.mark.parametrize("python", [(3, 9), (3, 10), (3, 15)])
def test_reject_unsupported_python_before_sdk(python, monkeypatch, capsys):
    monkeypatch.setattr(metadata, "version", lambda name: pytest.fail("解释器不支持时不检查依赖"))
    monkeypatch.setattr(sys, "argv", ["kmdr", "mcp", "serve"])
    with monkeypatch.context() as patch, pytest.raises(SystemExit) as failure:
        patch.setattr(sys, "version_info", python)
        entry_point()
    out, err = capsys.readouterr()
    assert failure.value.code and not out and "Python 3.11 至 3.14" in err and 'pip install "kmoe-manga-downloader[mcp]"' in err


@pytest.mark.parametrize("incompatible", [None, ("mcp", "2.4.0"), ("mcp", "3.0.0"), ("pydantic", "2.11.0"), ("uvicorn", "0.30.0")])
def test_service_dispatch_after_dependency_check(incompatible, monkeypatch, capsys):
    serve = Mock(return_value=0)
    versions = {"mcp": "2.4.1", "pydantic": "2.12.0", "uvicorn": "0.31.1"}
    for name in versions:
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    monkeypatch.setitem(sys.modules, "kmdr.frontend.mcp.http.server", SimpleNamespace(serve=serve))
    monkeypatch.setattr(metadata, "version", versions.__getitem__)
    monkeypatch.setattr(terminal, "execute", lambda *a: pytest.fail("服务不能调用终端命令"))
    monkeypatch.setattr(sys, "argv", ["kmdr", "mcp", "serve", "--dest", "books"])
    with monkeypatch.context() as patch:
        patch.setattr(sys, "version_info", (3, 11))
        if incompatible:
            name, version = incompatible
            versions[name] = version
            with pytest.raises(SystemExit) as failure:
                entry_point()
            assert failure.value.code and name in capsys.readouterr().err
            serve.assert_not_called()
        else:
            entry_point()
            serve.assert_called_once_with(argument_parser().parse_args(["serve", "--dest", "books"]))


@pytest.mark.parametrize("action", ["show", "reset"])
def test_token_dispatch_without_terminal_or_server(action, monkeypatch):
    monkeypatch.setattr(terminal, "execute", lambda *a: pytest.fail("令牌管理不能调用终端命令"))
    manage = Mock(return_value=14)
    monkeypatch.setitem(sys.modules, "kmdr.frontend.mcp.local.token", SimpleNamespace(manage_token=manage))
    monkeypatch.setitem(sys.modules, "mcp", None)
    monkeypatch.setattr(sys, "argv", ["kmdr", "mcp", "token", action])
    with pytest.raises(SystemExit) as failure:
        entry_point()
    assert failure.value.code == 14
    manage.assert_called_once_with(action)


@pytest.mark.parametrize(
    "argv",
    [
        ["serve", "--fast-auth"],
        ["serve", "--mode", "log"],
        ["serve", "--token", "fixture-secret"],
        ["serve", "--host", ""],
        ["serve", "--port", "fixture-secret"],
        ["serve", "--port", "0"],
        ["serve", "--port", "65536"],
        ["serve", "--dest", " "],
        ["serve", "--allow-file", "https://cdn.invalid"],
        ["token"],
        ["token", "show", "--dest", "books"],
        ["search_books", "fixture-secret"],
    ],
)
def test_reject_unknown_options_without_echo_or_terminal(argv, monkeypatch, capsys, isolated_config):
    monkeypatch.setattr(terminal, "execute", lambda *a: pytest.fail("不能将 MCP 参数交给终端命令"))
    monkeypatch.setattr(sys, "argv", ["kmdr", "mcp", *argv])
    with pytest.raises(SystemExit) as failure:
        entry_point()
    assert failure.value.code == 2 and not isolated_config.exists()
    out, err = capsys.readouterr()
    assert not out and "参数无效" in err and "fixture-secret" not in err
