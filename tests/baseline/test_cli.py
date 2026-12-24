"""1.2：b91410c 的常规命令、选项和有意不兼容的入口。"""

import argparse
import asyncio
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tests.offline_support import ACCOUNT, SITE

# 每个 token 对应一个参数；同组 / 表示完整同义拼写。位置参数不带 -。
OPTION_GROUPS = {
    "": "-v/--verbose --mode --fast-auth",
    "version": "",
    "login": "-u/--username -p/--password",
    "status": "-p/--proxy",
    "search": "keyword -p/--page -m/--minimal",
    "download": (
        "-d/--dest -l/--book-url -v/--volume -f/--format -t/--vol-type --max-size --limit --num-workers "
        "-p/--proxy -r/--retry -c/--callback -m/--method --vip --disable-multi-part --try-multi-part "
        "--fake-ua -P/--use-pool --per-cred-ratio --explain -b/--background"
    ),
    "config": "-l/--list-option -s/--set -b/--base-url -c/--clear -d/--delete/--unset",
    "pool": "",
    "pool add": "-u/--username -p/--password -o/--order -n/--note",
    "pool remove": "username",
    "pool list": "-r/--refresh --num-workers",
    "pool use": "username",
    "pool update": "username -n/--note -o/--order",
    "progress": "task_id --wait",
}


def test_cli_inventory_and_parser_defaults():
    from kmdr.core.defaults import argument_parser

    def subcommands(parser):
        return next((action.choices for action in parser._actions if isinstance(action, argparse._SubParsersAction)), {})

    root = argument_parser()
    commands = subcommands(root)
    assert tuple(commands) == ("version", "search", "download", "login", "status", "config", "pool", "profile", "progress")
    assert commands["pool"] is commands["profile"]
    pool = subcommands(commands["pool"])
    assert tuple(pool) == ("add", "remove", "list", "use", "update")
    parsers = {"": root, **commands, **{f"pool {name}": parser for name, parser in pool.items()}}
    del parsers["profile"]
    for name, parser in parsers.items():
        groups = [action.option_strings or [action.dest] for action in parser._actions if action.dest not in {"help", "command", "pool_command"}]
        assert {tuple(group) for group in groups} == {tuple(group.split("/")) for group in OPTION_GROUPS[name].split()}

    download = vars(root.parse_args(["download"]))
    assert download == dict(
        command="download",
        mode="interactive",
        verbose=False,
        fast_auth=False,
        dest=None,
        book_url=None,
        volume=None,
        format=None,
        vol_type="vol",
        max_size=None,
        limit=None,
        num_workers=None,
        proxy=None,
        retry=None,
        callback=None,
        method=1,
        vip=False,
        disable_multi_part=False,
        try_multi_part=False,
        fake_ua=False,
        use_pool=False,
        per_cred_ratio=1.0,
        explain=False,
        background=False,
    )
    assert root.parse_args(["search", "样本"]).page == 1
    assert root.parse_args(["pool", "add", "-u", ACCOUNT]).order == 0
    assert root.parse_args(["pool", "list"]).num_workers == 3
    assert root.parse_args(["progress", "fixture"]).wait == 0
    assert vars(root.parse_args(["-v", "download", "-v", "2", "-m", "2", "-P"])) == vars(
        root.parse_args(["--verbose", "download", "--volume", "2", "--method", "2", "--use-pool"])
    )
    assert root.parse_args(["search", "样本", "-m", "-p", "3"]).minimal
    assert root.parse_args(["config", "-b", SITE]).base_url == SITE


def test_effective_defaults_and_strategy_priority(restored_config):
    import kmdr.module  # noqa: F401
    from kmdr.core.bases import AUTHENTICATOR, DOWNLOADER, SESSION_MANAGER
    from kmdr.core.defaults import argument_parser

    async def exercise():
        parser = argument_parser()
        pure = DOWNLOADER.get(parser.parse_args(["download"]))
        assert type(pure).__name__ == "ReferViaDownloader"
        assert (pure._dest, pure._format.name, pure._retry, pure._semaphore._value) == (".", "EPUB", 3, 8)
        for key, value in {"format": "mobi", "retry": 7, "num_workers": 3, "method": 2, "use_pool": True, "proxy": SITE}.items():
            restored_config.set_option(key, value)

        for method, pool, outer, delegate in [
            (1, False, "ReferViaDownloader", None),
            (2, False, "DirectDownloader", None),
            (1, True, "FailoverDownloader", "ReferViaDownloader"),
            (2, True, "FailoverDownloader", "DirectDownloader"),
        ]:
            options = ["download", "-m", str(method), "-r", "0"] + (["-P"] if pool else [])
            downloader = DOWNLOADER.get(parser.parse_args(options))
            assert type(downloader).__name__ == outer
            assert (type(downloader._delegate).__name__ if pool else None) == delegate
            assert (downloader._format.name, downloader._retry, downloader._semaphore._value) == ("MOBI", 0, 3)
        inherited = parser.parse_args(["download"])
        assert type(DOWNLOADER.get(inherited)).__name__ == "ReferViaDownloader"
        assert (inherited.method, inherited.use_pool, inherited.retry) == (1, False, 7)
        assert SESSION_MANAGER.get(parser.parse_args(["status"]))._proxy == SITE
        assert SESSION_MANAGER.get(parser.parse_args(["status", "-p", "http://proxy.invalid"]))._proxy == "http://proxy.invalid"
        for command, expected in [
            (["search", "样本"], "LocalPoolAuthenticator"),
            (["download"], "LocalPoolAuthenticator"),
            (["status"], "CookieAuthenticator"),
            (["login", "-u", ACCOUNT, "-p", "fixture-password"], "LoginAuthenticator"),
        ]:
            assert type(AUTHENTICATOR.get(parser.parse_args(["--fast-auth", *command]))).__name__ == expected

    restored_config.config.option = {}
    asyncio.run(exercise())


def test_config_priority_applies_only_first_match(run_cli, restored_config):
    restored_config.config.option = {"retry": 2, "num_workers": 3}
    restored_config.set_base_url(None)
    flags = [["-b", SITE], ["-c", "option"], ["--unset", "retry"], ["-l"], ["-s", "retry=9"]]
    for ordering in (flags, flags[::-1]):
        assert run_cli("config", *[arg for pair in ordering for arg in pair])[0] == 0
        assert restored_config.config.base_url == SITE
        assert restored_config.option == {"retry": 2, "num_workers": 3}
    assert run_cli("config", "-s", "retry=9", "-l", "--unset", "retry", "-c", "option")[0] == 0
    assert restored_config.option == {}
    restored_config.config.option = {"retry": 2, "num_workers": 3}
    run_cli("config", "-s", "retry=9", "-l", "--unset", "retry")
    assert restored_config.option == {"num_workers": 3}
    restored_config.config.option = {"retry": 2}
    _, _, _, events = run_cli("--mode", "toolcall", "config", "-s", "retry=9", "-l")
    assert events[-1]["code"] == 0
    assert restored_config.option == {"retry": 9}
    run_cli("config", "-l")
    assert restored_config.option == {"retry": 9}


def test_registered_profile_does_not_dispatch_old_entry(run_cli, monkeypatch):
    from kmdr.core.bases import POOL_MANAGER

    operate = AsyncMock()
    manager = Mock(return_value=SimpleNamespace(operate=operate))
    monkeypatch.setattr(POOL_MANAGER, "get", manager)
    code, alias_help, _, _ = run_cli("profile", "list")
    assert code == 0 and "可用的子命令" in alias_help
    manager.assert_not_called()
    code, pool_text, _, _ = run_cli("pool", "list")
    assert code == 0 and "可用的子命令" not in pool_text
    assert manager.call_args.args[0].pool_command == "list"
    operate.assert_awaited_once()


def test_entry_messages_and_error_codes(run_cli, monkeypatch):
    from kmdr import __version__
    from kmdr.core.bases import AUTHENTICATOR, CATALOGERS, SESSION_MANAGER
    from kmdr.core.error import LoginError

    assert "可用的子命令" in run_cli()[1]
    assert "--book-url" in run_cli("download", "--help")[1]
    assert __version__ in run_cli("version")[1]
    assert run_cli("login")[0] == 2  # argparse OS 退出码，不是业务码。
    status, _, err, _ = run_cli("--mode", "toolcall", "download", "--method", "3")
    assert status == 1 and '"code": 13' in err
    status, _, _, events = run_cli("--mode", "toolcall", "version")
    assert status == 0 and events[-1]["data"] == {"version": __version__}

    @asynccontextmanager
    async def session():
        yield

    monkeypatch.setattr(SESSION_MANAGER, "get", lambda args: SimpleNamespace(session=AsyncMock(side_effect=session)))
    status, _, _, events = run_cli("--mode", "toolcall", "login", "-u", ACCOUNT)
    assert status == 0 and events[-1]["code"] == 43
    monkeypatch.setattr(AUTHENTICATOR, "get", lambda args: SimpleNamespace(authenticate=AsyncMock(return_value=object())))
    status, _, _, events = run_cli("--mode", "toolcall", "download")
    assert status == 0 and events[-1]["code"] == 43

    failure = AsyncMock(side_effect=LoginError("虚构凭证失效"))
    monkeypatch.setattr(AUTHENTICATOR, "get", lambda args: SimpleNamespace(authenticate=failure))
    status, _, _, events = run_cli("--mode", "toolcall", "status")
    assert status == 0 and events[-1]["code"] == 21
    auth = AsyncMock(return_value=object())
    monkeypatch.setattr(AUTHENTICATOR, "get", lambda args: SimpleNamespace(authenticate=auth))

    async def catalog(awaitable_cred):
        assert await awaitable_cred is auth.return_value
        return []

    lookup = Mock(return_value=SimpleNamespace(catalog=catalog))
    monkeypatch.setattr(CATALOGERS, "get", lookup)
    assert run_cli("--mode", "log", "search", "虚构书", "-p", "2")[0] == 0
    assert (lookup.call_args.args[0].keyword, lookup.call_args.args[0].page) == ("虚构书", 2)
    auth.assert_awaited_once()


def test_interactive_password_book_and_volume_inputs(run_cli, monkeypatch):
    from rich.prompt import IntPrompt, Prompt

    from kmdr.core import console, defaults
    from kmdr.core.bases import CATALOGERS
    from kmdr.core.context import session_var
    from kmdr.core.error import NotInteractableError
    from kmdr.core.structure import BookInfo, VolInfo, VolumeType
    from kmdr.module.authenticator.LoginAuthenticator import LoginAuthenticator
    from kmdr.module.lister import utils
    from kmdr.module.lister.CatalogGuidedLister import CatalogGuidedLister
    from kmdr.module.picker.ArgsFilterPicker import ArgsFilterPicker
    from kmdr.module.picker.DefaultVolPicker import DefaultVolPicker

    run_cli("version", terminal=True)
    password_or_volume = Mock(side_effect=["fixture-password", "2"])
    monkeypatch.setattr(Prompt, "ask", password_or_volume)
    assert LoginAuthenticator(ACCOUNT)._password == "fixture-password"
    assert password_or_volume.call_args.kwargs["password"] is True
    first = BookInfo("book1", "样本一", f"{SITE}/c/1.htm", "", "", "")
    second = BookInfo("book2", "样本二", f"{SITE}/c/2.htm", "", "", "")
    volumes = [VolInfo(f"v{i}", "", False, VolumeType.VOLUME, i, f"卷{i}", 1, 1.0) for i in (10, 20)]
    monkeypatch.setattr(IntPrompt, "ask", Mock(return_value=2))
    monkeypatch.setattr(CATALOGERS, "get", lambda args: SimpleNamespace(catalog=AsyncMock(return_value=[first, second])))
    detail = AsyncMock(return_value=(second, volumes))
    monkeypatch.setattr(utils, "extract_book_info_and_volumes", detail)
    marker = session_var.set(object())
    try:
        assert asyncio.run(CatalogGuidedLister().list(None)) == (second, volumes)
        assert detail.await_args.args[1:3] == (second.url, second)
    finally:
        session_var.reset(marker)
    assert DefaultVolPicker().pick(volumes) == ArgsFilterPicker("20").pick(volumes) == volumes[1:]
    assert password_or_volume.call_args.kwargs["default"] == "all"
    for args in [argparse.Namespace(mode="log"), argparse.Namespace(mode="interactive")]:
        run_cli("version", terminal=args.mode == "log")
        defaults.post_init(args)
        assert not console.is_interactive()
        with pytest.raises(NotInteractableError) as exc:
            DefaultVolPicker().pick(volumes)
        assert exc.value.code == 43


def test_removed_background_and_progress_observations(run_cli, monkeypatch):
    from kmdr.core import background

    spawn = Mock(return_value=("fixture-task", 123))
    monkeypatch.setattr(background, "start_background", spawn)
    status, _, _, events = run_cli("--mode", "toolcall", "download", "-b")
    assert status == 0 and events[-1]["data"] == {"task_id": "fixture-task", "pid": 123}
    spawn.assert_called_once_with(["--mode", "toolcall", "download", "-b"])
    status, _, _, events = run_cli("--mode", "toolcall", "progress", "fixture-task", "--wait", "0")
    # 3.9 在导入旧 task_query 时即因求值 dict | None 抛出 TypeError（code 50）。
    assert status == 0 and events[-1]["code"] == (50 if sys.version_info < (3, 10) else 45)


def test_legacy_callback_template_is_formatted_once(monkeypatch):
    from kmdr.core.structure import BookInfo, VolInfo, VolumeType
    from kmdr.module.downloader import misc

    child = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(misc.subprocess, "run", child)
    assert all(misc.construct_callback(value) is None for value in (None, " ", 42))
    book = BookInfo("book", "样本书", "", "", "", "")
    volume = VolInfo("v2", "", False, VolumeType.VOLUME, 2, "第二卷", 1, 1.0)
    callback = misc.construct_callback(" echo '{b.id}:{b.name}:{v.index}:{v.name}' ")
    assert callback(book, volume) == 0
    child.assert_called_once_with("echo 'book:样本书:2:第二卷'", shell=True, check=True)
