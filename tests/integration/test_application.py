"""真实引擎、终端编排与回环站点整合；不替换网关、来源或传输。"""

import ast
import asyncio
import io
import json
import re
import sys
from pathlib import Path

import pytest
from aiohttp import ClientSession
from rich.console import Console

from examples.engine_preview import preview
from kmdr import engine as api
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.engine._site import gateway as _gateway
from kmdr.frontend.terminal.arguments import argument_parser
from kmdr.frontend.terminal.commands import run

from .station import station


@pytest.fixture
def config(tmp_path, monkeypatch):
    target = tmp_path / ".kmdr"
    monkeypatch.setattr(_exclusive, "_config_path", lambda: target)
    return target


def test_terminal_dependency_boundary():
    root = Path(api.__file__).parent.parent
    forbidden = {"socket", "http", "requests", "aiohttp", "urllib3", "httpx", "httpx2", "urllib.request", "kmdr.kmoe.client"}
    for source in (root / "main.py", *(root / "frontend").rglob("*.py")):
        listener = source == root / "frontend" / "mcp" / "http" / "server.py"
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            # 仅服务入口需自行绑定入站监听端口，不得使用套接字建立出站连接。
            if listener and isinstance(node, ast.Attribute):
                assert node.attr not in {"connect", "connect_ex", "create_connection", "open_connection", "sendto", "sendmsg"}, source
            if isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(f"{node.module}.{item.name}" for item in node.names)]
            elif isinstance(node, ast.Import):
                names = [item.name for item in node.names if not (listener and item.name == "socket")]
            else:
                continue
            assert not any(
                name.startswith("kmdr.engine._") or any(name == key or name.startswith(key + ".") for key in forbidden) for name in names
            ), source


@pytest.mark.parametrize("method,pool", [("1", False), ("2", False), ("1", True), ("2", True)])
def test_terminal_real_engine_and_protocol(config, method, pool, monkeypatch):
    send = ClientSession._request
    observed = set()

    async def guarded(session, *args, **kwargs):
        # 从请求向外找第一个应用帧。终端经公共组件进入引擎，不能自行调用客户端或会话。
        frame = sys._getframe(1)
        while frame:
            module = frame.f_globals.get("__name__", "")
            if module.startswith("kmdr.") and module != "kmdr.kmoe.client":
                assert module.startswith("kmdr.engine."), module
                observed.add(module)
                break
            frame = frame.f_back
        else:
            pytest.fail("站点访问未经过引擎")
        del frame
        return await send(session, *args, **kwargs)

    monkeypatch.setattr(ClientSession, "_request", guarded)

    async def exercise():
        output = io.StringIO()
        console = Console(file=output, width=200, color_system=None)

        async def command(*argv):
            args = argument_parser().parse_args(["--mode", "log", *argv])
            assert await run(args, console=console) == 0

        async with station() as (url, mock):
            await command("config", "-b", url)
            await command("pool", "add", "-u", "one", "-p", "demo-input")
            await command("login", "-u", "one", "-p", "demo-input")
            await command("status")
            await command("--fast-auth", "search", "示例")
            assert mock.calls.count(("/my.php", "one")) == 3
            args = ["download", "-l", "/c/1.htm", "-v", "1", "-d", str(config.parent), "--disable-multi-part", "-m", method]
            if pool:
                args.append("-P")
            await command(*args, "--explain")
            assert not mock.busy.is_set()
            await command(*args)
            assert mock.busy.is_set() and mock.calls.count(("/data_book.php", None)) == 2
            assert mock.calls.count(("/getdownurl.php", "one")) == int(method == "1")
            assert mock.calls.count(("/dl/1/1/1/2/0/", "one")) == int(method == "2")
            assert [file.read_bytes() for file in config.parent.rglob("*.epub")] == [b"fixture-content"]
            assert {"kmdr.engine._site.gateway", "kmdr.engine._transfer.request"} <= observed
            assert not any(secret in output.getvalue() for secret in ("demo-input", "/getdownurl.php", "/content", "fixture-content"))

    asyncio.run(asyncio.wait_for(exercise(), 12))


@pytest.mark.parametrize("no_color", [True, False])
def test_interactive_download_with_and_without_color(config, monkeypatch, no_color):
    monkeypatch.setenv("TERM", "xterm-256color")
    if no_color:
        monkeypatch.setenv("NO_COLOR", "1")
    else:
        monkeypatch.delenv("NO_COLOR", raising=False)

    async def exercise():
        output = io.StringIO()
        console = Console(file=output, force_terminal=True, force_interactive=True, legacy_windows=False, width=100, log_path=False)
        async with station() as (url, mock):
            async with api.KmdrEngine() as engine:
                await prepare(engine, url)
            args = argument_parser().parse_args(["download", "-l", "/c/1.htm", "-v", "1", "-d", str(config.parent), "--disable-multi-part"])
            assert await run(args, console=console) == 0 and mock.busy.is_set()
            frame = output.getvalue()
            plain = re.sub(r"\x1b\[[0-9;]*m", "", frame)
            assert "[Kmoe][示例][卷1].epub" in frame and "100.0%" in frame and "完成 1，跳过 0，失败 0，取消 0" in plain
            assert ("\x1b[1;32m完成 1" in frame) is not no_color
            assert ("完成 1，跳过 0，失败 0，取消 0" in frame) is no_color
            assert ("\x1b[34m" in frame) is not no_color and ("\x1b[32m完成" in frame) is not no_color
            assert frame.count("\x1b[?25l") == frame.count("\x1b[?25h") > 0 and "进度展示已停止" not in frame
            assert not any(secret in frame for secret in ("demo-input", "/getdownurl.php", "/content", "fixture-content"))

    asyncio.run(asyncio.wait_for(exercise(), 12))


@pytest.mark.parametrize("mode", ["interactive", "log"])
def test_repeat_download_lists_only_skipped_filenames_once(config, mode):
    async def exercise():
        async with station() as (url, mock):
            async with api.KmdrEngine() as engine:
                await prepare(engine, url)

            async def download(volumes):
                output = io.StringIO()
                console = Console(file=output, force_terminal=True, force_interactive=True, legacy_windows=False, width=100, log_path=False)
                argv = ["--mode", mode, "download", "-l", "/c/1.htm", "-v", volumes, "-d", str(config.parent), "--disable-multi-part"]
                assert await run(argument_parser().parse_args(argv), console=console) == 0
                return re.sub(r"\x1b\[[0-9;]*m", "", output.getvalue())

            notices = [f"[Kmoe][示例][卷{i}].epub 已经存在，已跳过" for i in (1, 2, 3)]
            assert "已经存在" not in await download("1")
            mixed = await download("all")
            assert mixed.count(notices[0]) == 1 and mixed.count("已经存在") == 1 and "完成 2，跳过 1" in mixed
            again = await download("all")
            assert all(again.count(line) == 1 for line in notices)
            assert again.index(notices[0]) < again.index(notices[1]) < again.index(notices[2]) < again.index("批次已完成")
            assert "选中 3，完成 0，跳过 3，失败 0，取消 0" in again
            assert mock.calls.count(("/getdownurl.php", "one")) == mock.calls.count(("/content", None)) == 3

    asyncio.run(asyncio.wait_for(exercise(), 12))


async def prepare(engine, url):
    assert not (await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(url))).warnings
    accounts = engine.get(api.DefaultAccountManager)
    for user in ("one", "two"):
        assert (await accounts.add(api.AddAccountRequest(user, "demo-input"))).changed
    await accounts.use(api.AccountRequest("one"))
    return await engine.get(api.DefaultLister).list(api.ListRequest("/c/1.htm"))


def test_long_lived_engine_concurrent_refresh_preview_and_failover(config):
    async def exercise():
        async with station() as (url, mock), api.KmdrEngine(num_workers=2) as engine:
            details = await prepare(engine, url)
            auth = engine.get(api.CachedAuthenticator)
            identity = await auth.authenticate(api.AuthRequest())
            direct = engine.get(api.DirectDownloader)
            pool = engine.get(api.FailoverReferViaDownloader)
            options = api.DownloadOptions(dest=str(config.parent), disable_multi_part=True)
            first = await direct.plan(identity.account, details, api.VolumeSelection(ids={"1"}), options)
            mock.release.clear()
            running = await direct.submit(first)
            try:
                await asyncio.wait_for(mock.busy.wait(), 3)
                before = mock.calls.count(("/my.php", "one"))
                (view, _), second = await asyncio.gather(
                    preview(engine, "示例", "1", frozenset(["2"])), pool.plan(identity.account, details, api.VolumeSelection(ids={"2"}), options)
                )
                assert mock.calls.count(("/my.php", "one")) == before + 1 and view.selected == second.view.selected
                assert mock.forms == ["one", "two"]
                mock.invalid.add("one")
                other = await direct.submit(second)
            finally:
                mock.release.set()
            a, b = await asyncio.gather(pool.wait(running.batch_id), direct.wait(other.batch_id))
            assert a.summary.completed == b.summary.completed == 1
            assert [user for path, user in mock.calls if path == "/getdownurl.php"] == ["one", "two"]
            with pytest.raises(api.BusinessError) as error:
                await auth.authenticate(api.AuthRequest())
            assert error.value.code == 21
        saved = json.loads(config.read_bytes())
        assert saved["username"] == "one" and saved["cred_pool"][0]["status"] == "invalid"
        async with api.KmdrEngine() as restarted:
            with pytest.raises(api.BusinessError) as error:
                await restarted.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            assert error.value.code == 21

    asyncio.run(asyncio.wait_for(exercise(), 12))


@pytest.mark.parametrize("kind", [api.ReferViaDownloader, api.FailoverReferViaDownloader])
def test_preflight_timeout_is_local_even_during_execution(config, monkeypatch, kind):
    async def exercise():
        async with station() as (url, mock), api.KmdrEngine() as engine:
            mock.balance = 1
            details = await prepare(engine, url)
            account = engine.get(api.DefaultAuthenticator)
            real = _gateway.KmoeGateway.account_for

            async def unavailable(*args, **kwargs):
                raise _gateway._TransientCommunicationError()

            monkeypatch.setattr(_gateway.KmoeGateway, "account_for", unavailable)
            identity = await account.authenticate(api.AuthRequest(for_download=True))
            assert identity.verification is api.Verification.DEGRADED
            monkeypatch.setattr(_gateway.KmoeGateway, "account_for", real)
            d = engine.get(kind)
            opts = api.DownloadOptions(dest=str(config.parent))
            choice = api.VolumeSelection(ids={"1"})
            attempt = await d.plan(identity.account, details, choice, opts)
            normal = await account.authenticate(api.AuthRequest())
            assert (await d.plan(normal.account, details, choice, opts)).view.check.insufficient
            assert attempt.view.check.available_mb is None
            result = await d.wait((await d.submit(attempt)).batch_id)
            assert result.summary.completed == 1 and mock.calls.count(("/getdownurl.php", "one")) == 1
            mock.invalid.add("one")
            second = await d.plan(identity.account, details, api.VolumeSelection(ids={"2"}), opts)
            failed = await d.wait((await d.submit(second)).batch_id)
            assert failed.first_failure.code == (21 if kind is api.ReferViaDownloader else 23)
            with pytest.raises(api.BusinessError) as error:
                await d.plan(identity.account, details, choice, opts)
            assert error.value.code == 21 and mock.calls.count(("/getdownurl.php", "one")) == 2

    asyncio.run(asyncio.wait_for(exercise(), 12))
