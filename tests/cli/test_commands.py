import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from rich.prompt import Prompt

from kmdr import engine as api
from kmdr.frontend.terminal import download
from tests.offline_support import ACCOUNT, SITE

VIEW = api.AccountView(ACCOUNT, "active", None, warnings=(api.Notice.SAVE_FAILED,))
AUTH = api.AuthResult(api.AccountRef(), api.Verification.ONLINE, VIEW)


def test_login_online_and_hidden_even_with_fast_auth(invoke, monkeypatch):
    monkeypatch.setattr(download, "_stdin_is_interactive", lambda: True)
    prompt = Mock(return_value="fixture-secret")
    monkeypatch.setattr(Prompt, "ask", prompt)
    auth = SimpleNamespace(authenticate=AsyncMock(return_value=AUTH))
    argv = ["-v", "--fast-auth", "login", "-u", ACCOUNT]
    status, text, events = asyncio.run(invoke(argv, {api.DefaultAuthenticator: auth}, tty=True))
    assert status == 0 and events == [("enter", {}), api.DefaultAuthenticator, "exit"]
    assert "未知" in text and "保存失败" in text and "fixture-secret" not in text
    assert prompt.call_args.kwargs["password"] is True
    auth.authenticate.assert_awaited_once_with(api.AuthRequest(ACCOUNT, "fixture-secret"))


def test_status_only_uses_manager(invoke):
    proxy = "http://fixture:fixture-secret@proxy.invalid"
    manager = SimpleNamespace(status=AsyncMock(return_value=VIEW))
    argv = ["--fast-auth", "--mode", "log", "-v", "status", "-p", proxy]
    code, text, events = asyncio.run(invoke(argv, {api.DefaultAccountManager: manager}))
    assert code == 0 and events == [("enter", {}), api.DefaultAccountManager, "exit"]
    assert "未知" in text and "保存失败" in text and "fixture-secret" not in text
    manager.status.assert_awaited_once_with(api.StatusRequest(api.ConnectionOptions(proxy)))


@pytest.mark.parametrize("cached", [False, True])
def test_search_empty_page_and_shared_auth(invoke, cached):
    async def catalog(request, auth):
        assert request == api.CatalogRequest("样本", 2)
        assert await auth() is await auth() is AUTH
        return api.CatalogPage((), 2, 3, (api.Notice.INCOMPLETE_METADATA,))

    auth = SimpleNamespace(authenticate=AsyncMock(return_value=AUTH))
    components = {api.CachedAuthenticator if cached else api.DefaultAuthenticator: auth, api.DefaultCataloger: SimpleNamespace(catalog=catalog)}
    argv = ["search", "样本", "-p", "2"]
    code, text, _ = asyncio.run(invoke(["--fast-auth", *argv] if cached else argv, components))
    assert code == 0 and "2/3" in text and "共 0 本" in text and "资料缺失" in text
    auth.authenticate.assert_awaited_once_with(api.AuthRequest())


@pytest.mark.parametrize("fail", ["auth", "catalog", "cancel"])
def test_prepare_fails_or_command_cancelled(invoke, fail):
    async def exercise():
        error = api.BusinessError(21 if fail == "auth" else 53)
        active, finished = set(), set()
        ready = asyncio.Event()

        async def part(name):
            active.add(name)
            if len(active) == 2:
                ready.set()
            try:
                await ready.wait()
                if name == fail:
                    raise error
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                finished.add(name)

        components = {
            api.DefaultAuthenticator: SimpleNamespace(authenticate=lambda request: part("auth")),
            api.DefaultCataloger: SimpleNamespace(catalog=lambda request, auth: part("catalog")),
        }
        command = asyncio.create_task(invoke(["search", "样本"], components))
        await asyncio.wait_for(ready.wait(), 2)
        if fail == "cancel":
            command.cancel()
            with pytest.raises(asyncio.CancelledError):
                await command
        else:
            with pytest.raises(api.BusinessError) as failure:
                await asyncio.wait_for(command, 2)
            assert failure.value is error
        assert finished == {"catalog", "auth"}
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("argv", "operation", "expected"),
    [
        (["add", "-u", ACCOUNT, "-p", "fixture-secret", "-o", "3", "-n", "备注"], "add", api.AddAccountRequest(ACCOUNT, "fixture-secret", 3, "备注")),
        (["update", ACCOUNT, "-o", "2"], "update", api.UpdateAccountRequest(ACCOUNT, 2)),
        (["remove", ACCOUNT], "remove", api.AccountRequest(ACCOUNT)),
        (["use", ACCOUNT], "use", api.AccountRequest(ACCOUNT)),
        (["list"], "list", api.AccountListRequest()),
        (["list", "-r", "--num-workers", "7"], "refresh", api.AccountListRequest(7)),
    ],
)
def test_pool_and_profile_equal(invoke, argv, operation, expected):
    if argv[0] == "list":
        account = api.AccountView(ACCOUNT, "active", 100, warnings=(api.Notice.REFRESH_FAILED,))
        # 刻意不同于手算值；必须直接采用引擎汇总。
        result = api.AccountListResult((account,), None if operation == "refresh" else 99, (api.Notice.SAVE_FAILED,))
    else:
        result = api.OperationResult(True)
    operate = AsyncMock(return_value=result)
    manager = SimpleNamespace(**{operation: operate})
    pool = asyncio.run(invoke(["pool", *argv], {api.DefaultAccountManager: manager}))
    alias = asyncio.run(invoke(["profile", *argv], {api.DefaultAccountManager: manager}))
    assert pool == alias and pool[2] == [("enter", {}), api.DefaultAccountManager, "exit"]
    assert operate.await_args_list == [call(expected)] * 2
    assert "fixture-secret" not in pool[1]
    if argv[0] == "list":
        assert "刷新失败" in pool[1] and "保存失败" in pool[1]
        assert ("合计：未知" if operation == "refresh" else "合计：99.00 MB") in pool[1]


@pytest.mark.parametrize(
    ("args", "operation", "value"),
    [
        (["-b", SITE, "-c", "option", "--unset", "retry", "-l", "-s", "retry=9"], "set_base_url", api.SetBaseUrlRequest(SITE)),
        (["-s", "retry=9", "-l", "-d", "retry", "-c", "option", "-b", SITE], "set_base_url", api.SetBaseUrlRequest(SITE)),
        (["-s", "retry=9", "-l", "-d", "retry", "-c", "option"], "clear", api.ClearRequest("option")),
        (["-s", "retry=9", "-l", "--delete", "retry"], "unset", api.UnsetRequest("retry")),
        (["-s", "retry=9", "retry=0", "-l"], "set_options", api.SetOptionsRequest((("retry", "9"), ("retry", "0")))),
    ],
)
def test_config_first_matching_operation_only(invoke, args, operation, value):
    operate = AsyncMock(return_value=api.OperationResult(True))
    config = SimpleNamespace(**{operation: operate})
    code, _, events = asyncio.run(invoke(["config", *args], {api.DefaultConfigurer: config}))
    assert code == 0 and events == [("enter", {}), api.DefaultConfigurer, "exit"]
    operate.assert_awaited_once_with(value)


@pytest.mark.parametrize("argv", [["login", "-u", ACCOUNT], ["pool", "add", "-u", ACCOUNT], ["download"], ["download", "-l", f"{SITE}/c/1.htm"]])
@pytest.mark.parametrize("log", [True, False])
def test_noninteractive_incomplete_input_is_43(invoke, argv, log, monkeypatch):
    monkeypatch.setattr(download, "_stdin_is_interactive", lambda: True)
    monkeypatch.setattr(Prompt, "ask", lambda *a, **k: pytest.fail("不允许提问"))
    add = AsyncMock(side_effect=api.BusinessError(43))
    components = {
        api.DefaultConfigurer: SimpleNamespace(read=AsyncMock(return_value=api.ConfigView(SITE))),
        api.DefaultAccountManager: SimpleNamespace(add=add),
    }
    with pytest.raises(api.BusinessError) as failure:
        asyncio.run(invoke(["--mode", "log", *argv] if log else argv, components, tty=log))
    assert failure.value.code == 43
    if argv[0] == "pool":
        add.assert_awaited_once_with(api.AddAccountRequest(ACCOUNT, None))
    else:
        add.assert_not_awaited()
