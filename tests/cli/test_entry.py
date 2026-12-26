import argparse
import asyncio
import io
import json
import re
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from rich.prompt import Prompt

from kmdr import __version__
from kmdr import engine as api
from kmdr.frontend.terminal import commands
from kmdr.frontend.terminal.arguments import argument_parser
from kmdr.frontend.terminal.cli import execute
from kmdr.main import entry_point
from tests.offline_support import ACCOUNT, SITE


def test_entry_point_exit_code_and_no_configuration_on_syntax_error(monkeypatch, isolated_config, capsys):
    monkeypatch.setattr(sys, "argv", ["kmdr", "version"])
    assert entry_point() is None
    assert __version__ in capsys.readouterr().out
    for argv, code in ((["progress", "fixture"], 2), (["--mode", "log", "login", "-u", ACCOUNT], 43)):
        monkeypatch.setattr(sys, "argv", ["kmdr", *argv])
        with pytest.raises(SystemExit) as error:
            entry_point()
        assert error.value.code == code and not isolated_config.exists()


def test_arguments_against_migration_inventory():
    # 1.2 清单的保留部分独立固定在此；不导入历史快照或其测试环境。
    expected = {
        "": "-v/--verbose --mode --fast-auth",
        "version": "",
        "login": "-u/--username -p/--password",
        "status": "-p/--proxy",
        "search": "keyword -p/--page",
        "download": (
            "-d/--dest -l/--book-url -v/--volume -f/--format -t/--vol-type --max-size --limit --num-workers "
            "-p/--proxy -r/--retry -c/--callback -m/--method --vip --disable-multi-part --try-multi-part "
            "--fake-ua -P/--use-pool --per-cred-ratio --explain"
        ),
        "config": "-l/--list-option -s/--set -b/--base-url -c/--clear -d/--delete/--unset",
        "pool": "",
        "pool add": "-u/--username -p/--password -o/--order -n/--note",
        "pool remove": "username",
        "pool list": "-r/--refresh --num-workers",
        "pool use": "username",
        "pool update": "username -n/--note -o/--order",
    }

    def subcommands(parser):
        return next(action.choices for action in parser._actions if isinstance(action, argparse._SubParsersAction))

    root = argument_parser()
    names = subcommands(root)
    assert names["pool"] is names["profile"]
    parsers = {"": root, **names, **{f"pool {name}": parser for name, parser in subcommands(names["pool"]).items()}}
    del parsers["profile"]
    assert parsers.keys() == expected.keys()
    for name, parser in parsers.items():
        groups = [action.option_strings or [action.dest] for action in parser._actions if action.dest not in {"help", "command", "pool_command"}]
        assert {tuple(group) for group in groups} == {tuple(group.split("/")) for group in expected[name].split()}
    args = root.parse_args(["download"])
    assert (args.mode, args.method, args.use_pool, args.vol_type, args.per_cred_ratio) == ("interactive", 1, False, "vol", 1.0)
    assert args.dest is args.format is args.retry is args.num_workers is args.proxy is args.callback is None
    assert not any((args.vip, args.fast_auth, args.verbose, args.disable_multi_part, args.try_multi_part, args.fake_ua, args.explain))
    assert root.parse_args(["search", "样本"]).page == 1
    assert root.parse_args(["pool", "add", "-u", ACCOUNT]).order == 0
    assert root.parse_args(["pool", "list"]).num_workers == 3
    assert root.parse_args(["-v", "download", "-v", "2", "-m", "2", "-P"]) == root.parse_args(
        ["--verbose", "download", "--volume", "2", "--method", "2", "--use-pool"]
    )
    assert root.parse_args(["config", "-b", SITE]).base_url == SITE


@pytest.mark.parametrize(
    "argv",
    [
        ["login"],
        ["download", "-m", "3"],
        ["download", "-b"],
        ["download", "--background"],
        ["progress", "fixture-task", "--wait", "0"],
        ["--mode", "toolcall", "download"],
        ["search", "test", "-m"],
        ["search", "test", "--minimal"],
        ["login", "-u", ACCOUNT, "--unknown=fixture-secret"],
    ],
)
def test_reject_removed_or_invalid_before_dispatch(argv, monkeypatch, capsys):
    monkeypatch.setattr(commands, "run", lambda *a, **k: pytest.fail("参数错误时不能进入引擎"))
    with pytest.raises(SystemExit) as failure:
        execute(argv)
    assert failure.value.code == 2
    out, err = capsys.readouterr()
    assert "参数无效" in err and "fixture-secret" not in err and not out


def test_occupied_config_blocks_commands_before_io_and_prompts(isolated_config, monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("不应读取配置、获取组件或提示输入")

    async def exercise():
        async with api.KmdrEngine():
            with monkeypatch.context() as patches:
                patches.setattr(Prompt, "ask", unexpected)
                patches.setattr(Path, "read_bytes", unexpected)
                patches.setattr(api.KmdrEngine, "get", unexpected)
                assert await asyncio.to_thread(execute, []) == 0
                assert "可用的子命令" in capsys.readouterr().out
                assert await asyncio.to_thread(execute, ["version"]) == 0
                assert __version__ in capsys.readouterr().out
                with pytest.raises(SystemExit) as help_exit:
                    execute(["download", "--help"])
                assert help_exit.value.code == 0 and "--book-url" in capsys.readouterr().out
                for argv in (
                    ["login", "-u", ACCOUNT],
                    ["status"],
                    ["search", "样本"],
                    ["download"],
                    ["download", "--explain", "--num-workers", "0"],
                    ["config", "-l"],
                    ["config", "-s", "retry=4"],
                    ["pool", "add", "-u", ACCOUNT],
                    ["profile", "list"],
                ):
                    assert await asyncio.wait_for(asyncio.to_thread(execute, argv), timeout=3) == 14
                    assert "请先结束" in capsys.readouterr().out
        assert not isolated_config.exists()

    asyncio.run(exercise())


def test_verbose_config_never_prints_service_token(isolated_config, capsys):
    secret = "A" * 43
    isolated_config.write_text(json.dumps({"mcp": {"access_token": secret}}), encoding="ascii")
    assert execute(["-v", "config", "-l"]) == 0
    out, err = capsys.readouterr()
    assert secret not in out + err and "access_token" not in out + err


def test_startup_invalid_and_config_repair(isolated_config, capsys):
    assert execute(["download", "--num-workers", "0"]) == 41
    assert "num_workers" in capsys.readouterr().out and not isolated_config.exists()
    isolated_config.write_text(json.dumps({"option": {"num_workers": 0, "retry": -1}}), encoding="ascii")
    assert execute(["config", "-s", "num_workers=3", "retry=0", "invalid=value"]) == 41
    assert json.loads(isolated_config.read_bytes())["option"] == {"num_workers": 3, "retry": 0}
    assert execute(["config", "-s", "proxy=http://fixture:fixture-private@proxy.invalid", "callback=echo fixture-command"]) == 0
    assert execute(["-v", "config", "-l"]) == 0
    text = capsys.readouterr().out
    assert "proxy = 已设置" in text and "callback = 已设置" in text
    assert "fixture-private" not in text and "fixture-command" not in text
    assert execute(["status"]) == 21
    assert "请重新登录" in capsys.readouterr().out


@pytest.mark.parametrize("kind", list(api.CapacityReason))
def test_capacity_recovery(kind, monkeypatch, capsys):
    error = api.CapacityError(kind, required=5, available=2)
    monkeypatch.setattr(commands, "run", AsyncMock(side_effect=error))
    assert execute(["download"]) == 47
    text = capsys.readouterr().out
    assert "所需 5" in text and "可用 2" in text
    assert ("缩小下载范围" if kind is api.CapacityReason.BATCH_TOO_LARGE else "稍后重试") in text


def test_unexpected_exception_never_prints_request_or_traceback(monkeypatch, capsys):
    monkeypatch.setattr(commands, "run", AsyncMock(side_effect=RuntimeError("fixture-secret")))
    assert execute(["-v", "login", "-u", ACCOUNT, "-p", "fixture-other"]) == 50
    out, err = capsys.readouterr()
    assert "[50]" in out and not err and "fixture-" not in out and "Traceback" not in out


@pytest.mark.parametrize("mode", [[], ["--mode", "log"]])
@pytest.mark.parametrize("failed", [True, False])
def test_redirected_utf8_lifecycle_keeps_long_lines_and_original_stream(monkeypatch, mode, failed):
    from kmdr.frontend.terminal.output import Terminal

    name = "[Kmoe][" + "虚构书名" * 30 + "][第20卷🍎].epub"
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="gbk", errors="strict")

    async def report(args, *, console):
        Terminal(console, args.mode == "interactive").show(f"{name} 已经存在，已跳过")
        if failed:
            raise api.BusinessError(21)
        return 0

    monkeypatch.setattr(commands, "run", report)
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", stream)
        patch.setenv("FORCE_COLOR", "1")
        assert execute([*mode, "download"]) == (21 if failed else 0)
        assert sys.stdout is stream and stream.encoding == "gbk" and not stream.closed
    lines = raw.getvalue().decode("utf-8").splitlines()
    assert all(re.match(r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] ", line) for line in lines)
    assert "[Lifecycle:Start]" in lines[0] and "[Lifecycle:End]" in lines[-1]
    assert f"{name} 已经存在，已跳过" in lines[1]
    assert len(lines) == (4 if failed else 3)
    if failed:
        assert "[21]" in lines[2]


def test_invalid_method_names_option_without_echoing_bad_value(capsys):
    with pytest.raises(SystemExit) as error:
        execute(["download", "-m", "fixture-secret"])
    out, err = capsys.readouterr()
    assert error.value.code == 2 and not out
    assert "请检查 -m/--method" in err and "Refer" in err and "fixture-secret" not in err
