import asyncio
import io
import json
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from rich.console import Console
from rich.prompt import Confirm, IntPrompt, Prompt

from kmdr import engine as api
from kmdr.frontend.terminal import download
from kmdr.frontend.terminal.cli import execute
from kmdr.frontend.terminal.commands import wait_batch
from kmdr.frontend.terminal.output import Terminal
from kmdr.frontend.terminal.strategies import DOWNLOADER
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType
from tests.offline_support import ACCOUNT, COOKIE, SITE

BOOK = BookInfo("1", "样本", f"{SITE}/c/1.htm", "作者", "", "")
VOLUMES = tuple(VolInfo(str(i), "", False, VolumeType.VOLUME, i, f"卷{i}", 1, 4.0) for i in (10, 20))
DETAILS = api.BookDetails(BOOK, VOLUMES)
VIEW = api.ConfigView(SITE, dest="saved", format="mobi", retry=7, num_workers=3, proxy_display="已设置", callback_configured=True)
AUTH = api.AuthResult(api.AccountRef(), api.Verification.ONLINE, api.AccountView(ACCOUNT, "active", 200))
ARGS = ["download", "-l", BOOK.url, "-v", "20"]


def components(strategy, downloader):
    return {
        api.DefaultConfigurer: SimpleNamespace(read=AsyncMock(return_value=VIEW)),
        api.DefaultAuthenticator: SimpleNamespace(authenticate=AsyncMock(return_value=AUTH)),
        api.DefaultLister: SimpleNamespace(list=AsyncMock(return_value=DETAILS)),
        strategy: downloader,
    }


def plan(check=None):
    if check is None:
        check = api.QuotaCheck(4, None)
    return api.DownloadPlan(api.DownloadPlanView(BOOK, VOLUMES[1:], "target", "mobi", "refer", False, VOLUMES[1:], (), 4, check))


@pytest.mark.parametrize("method,pool", [(1, False), (1, True), (2, False), (2, True)])
def test_choose_after_config_then_submit_exact_plan_and_wait(invoke, monkeypatch, method, pool):
    expected = {
        (1, False): api.ReferViaDownloader,
        (1, True): api.FailoverReferViaDownloader,
        (2, False): api.DirectDownloader,
        (2, True): api.FailoverDirectDownloader,
    }[method, pool]
    callback = " echo '{b.id}:{b.name}:{v.index}:{v.name}' "
    proxy = "http://fixture:fixture-secret@proxy.invalid"
    argv = ["-v", *ARGS, "-m", str(method), "-p", proxy, "--num-workers", "1", "-r", "0", "-c", callback, "--fake-ua"]
    if pool:
        argv.append("-P")
    issued = plan()
    counts = api.BatchSummary(selected=1, completed=1)
    result = api.BatchResult("batch", api.BatchState.SUCCEEDED, (api.VolumeResult(VOLUMES[1], api.VolumeState.COMPLETED),), counts)
    events = []

    async def watch(batch_id):
        assert batch_id == "batch"
        events.append("watch")
        yield api.BatchSnapshot(batch_id, result.state, counts, result=result)

    async def wait(batch_id):
        assert batch_id == "batch"
        events.append("wait")
        return result

    initial = api.BatchSnapshot("batch", api.BatchState.QUEUED, api.BatchSummary(selected=1))
    worker = SimpleNamespace(
        plan=AsyncMock(return_value=issued), submit=AsyncMock(return_value=api.SubmissionResult(initial)), watch=watch, wait=wait
    )
    parts = components(expected, worker)
    selection = Mock(wraps=DOWNLOADER.get)
    monkeypatch.setattr(DOWNLOADER, "get", selection)
    status, text, lookups = asyncio.run(invoke(argv, parts))
    assert lookups == [("enter", {"num_workers": 1}), api.DefaultConfigurer, api.DefaultAuthenticator, api.DefaultLister, expected, "exit"]
    parts[api.DefaultConfigurer].read.assert_awaited_once_with()
    selection.assert_called_once()
    merged = selection.call_args.args[0]
    assert (merged.dest, merged.format, merged.retry, merged.num_workers) == ("saved", "mobi", 0, 1)
    connection = api.ConnectionOptions(proxy, True)
    parts[api.DefaultAuthenticator].authenticate.assert_awaited_once_with(api.AuthRequest(for_download=True, connection=connection))
    assert parts[api.DefaultLister].list.await_args.args[0] == api.ListRequest(BOOK.url, connection=connection)
    worker.plan.assert_awaited_once_with(
        AUTH.account,
        DETAILS,
        api.VolumeSelection(indices={20}, vol_type=VolumeType.VOLUME),
        api.DownloadOptions(dest="saved", format="mobi", retry=0, callback=callback, connection=connection),
    )
    assert worker.plan.await_args.args[1] is DETAILS
    worker.submit.assert_awaited_once_with(issued)
    assert events == ["watch", "wait"] and status == 0
    assert text.count("完成 1") == 1 and "fixture-secret" not in text and "{b.id}" not in text
    assert "在线认证完成" in text and "获取到 2 卷" in text and "选择了 1 卷" in text and "保存位置：target" in text


def test_interactive_and_index_preview_reuse_details(invoke, monkeypatch):
    monkeypatch.setattr(download, "_stdin_is_interactive", lambda: True)
    monkeypatch.setattr(IntPrompt, "ask", Mock(return_value=2))
    rows = Mock(return_value="2,99")
    monkeypatch.setattr(Prompt, "ask", rows)
    monkeypatch.setattr(Confirm, "ask", lambda *a, **kw: pytest.fail("预览不应确认"))
    other = BookInfo("2", "其他书", f"{SITE}/c/2.htm", "", "", "")
    selected = []

    async def catalog(request, auth):
        assert request == api.CatalogRequest() and await auth() is AUTH
        return api.CatalogPage((other, BOOK))

    async def details(request, auth):
        assert request == api.ListRequest(BOOK.url, BOOK if not selected else None)
        assert await auth() is AUTH
        return DETAILS

    async def preview(account, details, selection, options):
        assert account is AUTH.account and details is DETAILS
        assert options.connection.proxy is options.callback is None
        assert options.retry == 7 and options.format == "mobi"
        if not selected:
            assert selection == api.VolumeSelection(ids={"20"})
        else:
            assert selection == api.VolumeSelection(indices={20}, vol_type=VolumeType.VOLUME, max_size=4.0, limit=1)
        selected.append(selection)
        return plan(api.QuotaCheck(4, 0))

    worker = SimpleNamespace(plan=preview)
    parts = components(api.ReferViaDownloader, worker)
    parts[api.DefaultCataloger] = SimpleNamespace(catalog=AsyncMock(side_effect=catalog))
    parts[api.DefaultLister].list = AsyncMock(side_effect=details)
    for argv in (["download", "--explain"], [*ARGS, "--max-size", "4", "--limit", "1", "--explain"]):
        status, text, _ = asyncio.run(invoke(argv, parts, tty=True))
        assert status == 0 and "预计消耗：4.00 MB" in text and "可用额度：0.00 MB" in text
    assert len(selected) == 2 and rows.call_args.kwargs["default"] == "all"
    assert parts[api.DefaultAuthenticator].authenticate.await_count == parts[api.DefaultLister].list.await_count == 2
    parts[api.DefaultCataloger].catalog.assert_awaited_once()


@pytest.mark.parametrize("code", [42, 53])
def test_no_selection_after_empty_followed_or_failed_details(invoke, monkeypatch, code):
    monkeypatch.setattr(download, "_stdin_is_interactive", lambda: True)
    parts = components(api.ReferViaDownloader, object())
    parts[api.DefaultCataloger] = SimpleNamespace(catalog=AsyncMock(return_value=api.CatalogPage(())))
    parts[api.DefaultLister].list.side_effect = api.BusinessError(53)
    with pytest.raises(api.BusinessError) as failure:
        asyncio.run(invoke(["download"] if code == 42 else ARGS, parts, tty=True))
    assert failure.value.code == code
    assert parts[api.DefaultLister].list.await_count == (code == 53)


@pytest.mark.parametrize("interactive", [True, False])
def test_confirmation_uses_plan_check_not_login_balance(invoke, monkeypatch, interactive):
    monkeypatch.setattr(download, "_stdin_is_interactive", lambda: True)
    answer = Mock(return_value=False)
    monkeypatch.setattr(Confirm, "ask", answer)
    issued = plan(api.QuotaCheck(4, 1))
    warnings = (api.Notice.INSUFFICIENT, api.Notice.SAVE_FAILED)
    issued = api.DownloadPlan(replace(issued.view, warnings=warnings))
    worker = SimpleNamespace(plan=AsyncMock(return_value=issued), submit=AsyncMock(return_value=api.SubmissionResult(None, warnings)))
    parts = components(api.ReferViaDownloader, worker)
    status, text, _ = asyncio.run(invoke(ARGS if interactive else ["--mode", "log", *ARGS], parts, tty=True))
    assert status == 0
    if interactive:
        assert answer.call_args.kwargs["default"] is False
        worker.submit.assert_not_awaited()
    else:
        answer.assert_not_called()
        worker.submit.assert_awaited_once_with(issued)
        assert text.count("警告") == 2 and "选中 0" in text and "完成 0" in text


def test_command_reports_failed_batch_and_volume_warning_once(invoke):
    counts = api.BatchSummary(selected=2, failed=1, cancelled=1)
    failure = api.BusinessError(51).info
    warnings = (api.Notice.SAVE_FAILED,)
    volumes = (
        api.VolumeResult(VOLUMES[0], api.VolumeState.FAILED, error=failure, warnings=warnings),
        api.VolumeResult(VOLUMES[1], api.VolumeState.CANCELLED, cancelled_by_failure=True),
    )
    result = api.BatchResult("b", api.BatchState.FAILED, volumes, counts, failure, warnings)
    snapshot = api.BatchSnapshot("b", result.state, counts, result=result)

    async def watch(batch_id):
        yield snapshot

    worker = SimpleNamespace(
        plan=AsyncMock(return_value=plan()),
        submit=AsyncMock(return_value=api.SubmissionResult(snapshot)),
        watch=watch,
        wait=AsyncMock(return_value=result),
    )
    code, text, _ = asyncio.run(invoke(ARGS, components(api.ReferViaDownloader, worker)))
    assert code == 51 and "首因 [51]" in text and "失败 1，取消 1" in text
    assert "卷20：因同批失败取消" in text and text.count(api.Notice.SAVE_FAILED.value) == 1
    worker.wait.assert_awaited_once_with("b")


@pytest.mark.parametrize("method,pool", [(1, False), (1, True), (2, False), (2, True)])
def test_real_cached_pipeline_with_existing_target(isolated_config, tmp_path, monkeypatch, capsys, method, pool):
    # 完整引擎只替换详情查询，缓存有效且文件已存在，绝不访问站点或执行回调。
    entry = {"cookies": COOKIE, "username": ACCOUNT, "level": 1, "user_quota": {"total": 20, "used": 0, "reset_day": 1, "update_at": time.time()}}
    options = {"dest": str(tmp_path), "num_workers": 0, "retry": -1, "method": 2, "use_pool": True, "format": "mobi"}
    raw = json.dumps({"username": ACCOUNT, "cookie": COOKIE, "cred_pool": [entry], "option": options}).encode("ascii")
    isolated_config.write_bytes(raw)
    directory = tmp_path / BOOK.name
    directory.mkdir()
    target = directory / "[Kmoe][样本][卷20].mobi"
    target.write_bytes(b"existing")
    details = AsyncMock(return_value=DETAILS)
    monkeypatch.setattr(api.DefaultLister, "list", details)
    argv = ["--fast-auth", *ARGS, "--num-workers", "1", "-r", "0", "-m", str(method)]
    if pool:
        argv.append("-P")
    assert execute([*argv, "--explain"]) == 0
    preview = capsys.readouterr().out
    assert "已有：卷20" in preview and "预计消耗：0.00 MB" in preview
    assert ("凭证池" if pool else "当前账号") in preview
    assert ("direct" if method == 2 else "refer") in preview
    assert execute(argv) == 0
    text = capsys.readouterr().out
    assert "跳过 1" in text and text.count(f"{target.name} 已经存在，已跳过") == 1
    assert details.await_count == 2 and target.read_bytes() == b"existing" and isolated_config.read_bytes() == raw


def test_duplicate_submission_does_not_claim_file_exists(invoke):
    volume = replace(VOLUMES[1], name="[red]卷20\x1b[2J")
    skip = api.VolumeResult(volume, api.VolumeState.SKIPPED, skip_reason=api.SkipReason.DUPLICATE, original_task_id="private-id")
    counts = api.BatchSummary(1, skipped=1)
    result = api.BatchResult("b", api.BatchState.SUCCEEDED, (skip,), counts)
    snapshot = api.BatchSnapshot("b", result.state, counts, skipped=(skip,), result=result)

    async def watch(batch_id):
        yield snapshot

    worker = SimpleNamespace(
        plan=AsyncMock(return_value=plan()),
        submit=AsyncMock(return_value=api.SubmissionResult(snapshot)),
        watch=watch,
        wait=AsyncMock(return_value=result),
    )
    status, text, _ = asyncio.run(invoke(ARGS, components(api.ReferViaDownloader, worker), tty=True))
    assert status == 0 and text.count("已有相同下载任务，已跳过") == 1 and "[red]卷20" in text
    assert all(value not in text for value in ("已经存在", "private-id", "\x1b[2J"))


def test_interactive_and_argument_paths_issue_same_real_plan(isolated_config, monkeypatch, capsys):
    entry = {"cookies": COOKIE, "username": ACCOUNT, "level": 1, "user_quota": {"total": 20, "used": 0, "reset_day": 1, "update_at": time.time()}}
    isolated_config.write_text(json.dumps({"username": ACCOUNT, "cookie": COOKIE, "cred_pool": [entry]}), encoding="ascii")
    monkeypatch.setattr(download, "_interactive", lambda *args: True)
    monkeypatch.setattr(download, "_stdin_is_interactive", lambda: True)
    monkeypatch.setattr(IntPrompt, "ask", Mock(return_value=1))
    monkeypatch.setattr(Prompt, "ask", Mock(return_value="2,99"))
    followed = AsyncMock(return_value=api.CatalogPage((BOOK,)))
    listing = AsyncMock(return_value=DETAILS)
    monkeypatch.setattr(api.DefaultCataloger, "catalog", followed)
    monkeypatch.setattr(api.DefaultLister, "list", listing)
    issue = api.ReferViaDownloader.plan
    plans = []

    async def capture(self, account, details, selection, options):
        assert details is DETAILS
        issued = await issue(self, account, details, selection, options)
        plans.append(tuple(volume.id for volume in issued.view.selected))
        return issued

    monkeypatch.setattr(api.ReferViaDownloader, "plan", capture)
    for args in (["download"], ARGS):
        assert execute(["--fast-auth", *args, "--explain"]) == 0
    assert plans == [("20",), ("20",)] and listing.await_count == 2
    followed.assert_awaited_once()
    assert execute(["--fast-auth", "download", "-l", BOOK.url, "-v", "99"]) == 0
    text = capsys.readouterr().out
    assert plans[-1] == () and "选中 0，完成 0，跳过 0，失败 0，取消 0" in text
    assert text.count("没有可下载的卷。") == 1
    assert execute(["--fast-auth", "download", "-l", BOOK.url, "-v", "3-1"]) == 12
    assert "起始卷号必须小于或等于结束卷号" in capsys.readouterr().out
    assert len(plans) == 3


def test_log_preview_missing_pages_and_different_quota_bases(invoke):
    view = replace(plan().view, selected=VOLUMES, skipped=VOLUMES[:1], check=api.QuotaCheck(8, 6), warnings=(api.Notice.INSUFFICIENT,))
    parts = components(api.ReferViaDownloader, SimpleNamespace(plan=AsyncMock(return_value=api.DownloadPlan(view))))
    parts[api.DefaultLister].list.return_value = replace(DETAILS, warnings=(api.Notice.INCOMPLETE_METADATA,))
    code, text, _ = asyncio.run(invoke(["--mode", "log", *ARGS, "--explain"], parts))
    assert code == 0 and "DEBUG:" not in text and "缺少有效页数" in text
    assert "待下载：卷20（4.00 MB）" in text and "全部选中卷计算（8.00 MB）" in text
    assert "预计消耗：4.00 MB" in text and "可用额度：6.00 MB" in text


@pytest.mark.parametrize("display", ["none", "normal", "early", "error"])
def test_wait_after_watch_or_directly(display):
    failure = api.BusinessError(51).info
    counts = api.BatchSummary(4, 1, 1, 1, 1)
    result = api.BatchResult("b", api.BatchState.FAILED, (), counts, failure)
    calls = []

    async def watch(batch_id):
        calls.append(("watch", batch_id))
        if display == "error":
            raise RuntimeError("fixture-private")
        if display == "normal":
            yield api.BatchSnapshot("b", result.state, counts, result=result)

    async def wait(batch_id):
        calls.append(("wait", batch_id))
        return result

    output = io.StringIO()
    terminal = Terminal(Console(file=output, width=200, log_path=False), False)
    worker = SimpleNamespace(watch=watch, wait=wait)
    assert asyncio.run(wait_batch(worker, "b", terminal, show_progress=display != "none")) is result
    assert calls == ([("wait", "b")] if display == "none" else [("watch", "b"), ("wait", "b")])
    text = output.getvalue()
    assert "选中 4，完成 1，跳过 1，失败 1，取消 1" in text
    assert text.count("首因 [51]") == 1 and "fixture-private" not in text


@pytest.mark.parametrize("display", [True, False])
def test_command_interruption_cancels_and_waits_despite_second_cancel(display):
    async def exercise():
        started, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []

        async def watch(batch_id):
            try:
                yield api.BatchSnapshot(batch_id, api.BatchState.RUNNING, api.BatchSummary(1))
                started.set()
                await asyncio.Future()
            finally:
                calls.append("closed")

        async def cancel_batch(batch_id):
            calls.append(("cancel", batch_id))
            stopping.set()
            await release.wait()

        async def wait(batch_id):
            if not stopping.is_set():
                started.set()
                await asyncio.Future()
            calls.append(("joined", batch_id))
            return api.BatchResult(batch_id, api.BatchState.CANCELLED, (), api.BatchSummary(selected=1, cancelled=1))

        worker = SimpleNamespace(watch=watch, cancel_batch=cancel_batch, wait=wait)
        terminal = Terminal(Console(file=io.StringIO(), force_terminal=True, force_interactive=True, legacy_windows=False), True)
        command = asyncio.create_task(wait_batch(worker, "b", terminal, show_progress=display))
        await asyncio.wait_for(started.wait(), 2)
        command.cancel()
        await asyncio.wait_for(stopping.wait(), 2)
        command.cancel()
        await asyncio.sleep(0)
        assert not command.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await command
        assert calls == (["closed"] if display else []) + [("cancel", "b"), ("joined", "b")]
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(exercise())
