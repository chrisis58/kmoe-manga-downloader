"""管理命令的交互恢复：仅使用内存终端、模拟账号和离线入口创建的临时配置。"""

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from rich.live import Live
from rich.prompt import Prompt

from kmdr import engine as api
from kmdr.frontend.terminal import download, management
from kmdr.frontend.terminal.cli import execute
from tests.offline_support import ACCOUNT, COOKIE


def test_duplicate_add_without_password_only_checks_local_members(isolated_config, monkeypatch, capsys):
    member = {"username": ACCOUNT, "cookies": COOKIE, "level": 1, "user_quota": {"reset_day": 1, "total": 10, "used": 0}}
    original = json.dumps({"cred_pool": [member]}).encode("ascii")
    isolated_config.write_bytes(original)
    monkeypatch.setattr(Prompt, "ask", lambda *a, **kw: pytest.fail("已有账号不应询问密码"))
    assert execute(["--mode", "log", "profile", "add", "-u", ACCOUNT]) == 0
    assert "账号已存在" in capsys.readouterr().out
    assert isolated_config.read_bytes() == original


@pytest.mark.parametrize("action", ["duplicate", "new", "busy"])
def test_add_prompts_only_after_local_password_required(invoke, monkeypatch, action):
    monkeypatch.setattr(download, "_stdin_is_interactive", lambda: True)
    prompt = Mock(return_value="fixture-password")
    monkeypatch.setattr(Prompt, "ask", prompt)
    first = {"duplicate": api.OperationResult(False), "new": api.BusinessError(43), "busy": api.BusinessError(24)}[action]
    add = AsyncMock(side_effect=[first, api.OperationResult(True, (api.Notice.SAVE_FAILED,))])
    command = invoke(["pool", "add", "-u", ACCOUNT, "-o", "2", "-n", "示例"], {api.DefaultAccountManager: SimpleNamespace(add=add)}, tty=True)
    expected = [call(api.AddAccountRequest(ACCOUNT, None, 2, "示例"))]
    if action == "busy":
        with pytest.raises(api.BusinessError) as error:
            asyncio.run(command)
        assert error.value is first
    else:
        code, text, _ = asyncio.run(command)
        assert code == 0 and "fixture-password" not in text
        if action == "duplicate":
            assert "账号已存在" in text and "正在连接" not in text
        else:
            expected.append(call(api.AddAccountRequest(ACCOUNT, "fixture-password", 2, "示例")))
            assert "正在连接" in text and "已添加账号" in text and "保存失败" in text
            assert prompt.call_count == 1 and prompt.call_args.kwargs["password"] is True
    if action != "new":
        prompt.assert_not_called()
    assert add.await_args_list == expected


@pytest.fixture
def displays(monkeypatch):
    started = []
    start = Live.start

    def capture(live, *args, **kwargs):
        started.append(live)
        return start(live, *args, **kwargs)

    monkeypatch.setattr(Live, "start", capture)
    return started


def test_refresh_renders_each_completed_account_in_one_live_then_uses_final_summary(invoke, displays):
    first = api.AccountView("fixture-a", "active", 13.0, order=2, nickname="[red]昵称[/red]")
    second = api.AccountView("fixture-b", "invalid", None, order=1, warnings=(api.Notice.REFRESH_FAILED,))

    async def refresh(request):
        assert request.num_workers == 2 and request.on_refresh is not None
        (live,) = displays
        request.on_refresh(first)
        live.refresh()
        text = live.console.file.getvalue()
        assert "fixture-a" in text and "fixture-b" not in text and "[red]昵称[/red]" in text
        request.on_refresh(second)
        live.refresh()
        text = live.console.file.getvalue()
        assert "fixture-b" in text and "刷新失败" in text and "剩余可用总额度" not in text
        return api.AccountListResult((first, second), 99.0, (api.Notice.SAVE_FAILED,))

    manager = SimpleNamespace(refresh=AsyncMock(side_effect=refresh))
    argv = ["profile", "list", "-r", "--num-workers", "2"]
    code, text, _ = asyncio.run(invoke(argv, {api.DefaultAccountManager: manager}, tty=True))
    assert code == 0 and manager.refresh.await_count == len(displays) == 1
    assert not displays[0].is_started
    assert text.count("剩余可用总额度: 99.00 MB") == 1 and "保存失败" in text


def test_cancelled_refresh_stops_live_without_retry_or_fake_summary(invoke, displays):
    refresh = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(invoke(["pool", "list", "-r"], {api.DefaultAccountManager: SimpleNamespace(refresh=refresh)}, tty=True))
    assert refresh.await_count == len(displays) == 1
    assert not displays[0].is_started and "剩余可用总额度" not in displays[0].console.file.getvalue()


@pytest.mark.parametrize("log", [True, False])
def test_refresh_without_interactive_output_does_not_start_live(invoke, monkeypatch, log):
    monkeypatch.setattr(management, "Live", lambda **kw: pytest.fail("非交互模式不应启动 Live"))
    refresh = AsyncMock(return_value=api.AccountListResult((), None))
    argv = ["pool", "list", "-r"]
    components = {api.DefaultAccountManager: SimpleNamespace(refresh=refresh)}
    code, text, _ = asyncio.run(invoke(["--mode", "log", *argv] if log else argv, components, tty=log))
    assert code == 0 and "同步凭证池状态" not in text
    assert refresh.await_count == 1 and refresh.await_args.args[0].on_refresh is None


def test_config_reports_safe_names_in_order_without_values(invoke):
    configure = AsyncMock(return_value=api.OperationResult(True))
    argv = ["config", "-s", "dest=.", "fixture-invalid", "proxy=fixture-private", "callback=fixture-command", "retry=3", "retry=0"]
    code, text, _ = asyncio.run(invoke(argv, {api.DefaultConfigurer: SimpleNamespace(set_options=configure)}))
    assert code == 0 and "fixture-" not in text and "key=value" in text and "绝对路径" in text
    assert text.index("dest") < text.index("proxy") < text.index("callback") < text.index("retry")
    assert text.count("retry") == 2
    configure.assert_awaited_once_with(
        api.SetOptionsRequest((("dest", "."), ("proxy", "fixture-private"), ("callback", "fixture-command"), ("retry", "3"), ("retry", "0")))
    )


def test_partial_config_reports_only_accepted_prefix_and_writes_once(isolated_config, capsys, monkeypatch):
    # 排除首次初始化空配置的独立写入，只统计这次选项事务。
    isolated_config.write_bytes(b"{}")
    replace = Mock(wraps=os.replace)
    monkeypatch.setattr(os, "replace", replace)
    assert execute(["config", "-s", "retry=2", "retry=0", "callback=fixture-command", "format=fixture-bad", "num_workers=3"]) == 41
    text = "".join(capsys.readouterr().out.splitlines())
    assert "已保存：retry、callback" in text and "epub" in text and "后续选项未应用" in text
    assert "fixture-" not in text and "num_workers" not in text
    assert replace.call_count == 1 and json.loads(isolated_config.read_bytes())["option"] == {"retry": 0, "callback": "fixture-command"}


def test_failed_partial_save_is_not_reported_as_persisted(isolated_config, capsys, monkeypatch):
    isolated_config.write_bytes(b"{}")
    monkeypatch.setattr(os, "replace", Mock(side_effect=PermissionError("fixture-io")))
    assert execute(["config", "-s", "proxy=fixture-private", "fixture-unknown=value"]) == 41
    text = "".join(capsys.readouterr().out.splitlines())
    assert "首次保存失败：proxy" in text and "退出时可能重试" in text and "可用配置项" in text
    assert "已保存" not in text and "fixture-" not in text and isolated_config.read_bytes() == b"{}"


def test_partial_save_can_succeed_on_exit(isolated_config, capsys, monkeypatch):
    isolated_config.write_bytes(b"{}")
    replace = os.replace
    attempts = []

    def fail_once(source, dest):
        attempts.append(dest)
        if len(attempts) == 1:
            raise PermissionError("fixture-io")
        replace(source, dest)

    monkeypatch.setattr(os, "replace", fail_once)
    assert execute(["config", "-s", "callback=fixture-command", "retry=-1"]) == 41
    text = capsys.readouterr().out
    assert "首次保存失败：callback" in text and "核对最终配置" in text and "仅在内存" not in text and "fixture-" not in text
    assert attempts == [isolated_config, isolated_config] and json.loads(isolated_config.read_bytes())["option"] == {"callback": "fixture-command"}


@pytest.mark.parametrize("exists", [False, True])
def test_directory_error_identifies_problem_without_echoing_value(isolated_config, tmp_path, capsys, monkeypatch, exists):
    isolated_config.write_bytes(b"{}")
    dest = tmp_path / "fixture-private-dir"
    if exists:
        dest.mkdir()
        access = os.access
        monkeypatch.setattr(os, "access", lambda path, *a, **kw: False if path == str(dest) else access(path, *a, **kw))
    assert execute(["config", "-s", f"dest={dest}"]) == 41
    text = capsys.readouterr().out
    assert ("目标目录不可写" if exists else "目标目录不存在或不是目录") in text
    assert "fixture-private-dir" not in text and isolated_config.read_bytes() == b"{}"
