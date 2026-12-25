"""每条命令一个引擎作用域。Namespace 到此为止，组件仅接收业务请求。"""

import asyncio
from argparse import Namespace
from collections.abc import Awaitable
from contextlib import nullcontext
from typing import TypeVar

from rich.console import Console

from kmdr import __version__
from kmdr import engine as api

from .arguments import argument_parser, effective_download
from .download import confirm_download, render_batch, summary_text
from .management import _config, _password, _pool
from .output import Terminal, error_text, literal
from .picker import PICKERS, choose_book
from .routes import ACCOUNT_MANAGER, AUTHENTICATOR, CATALOGERS, CONFIGURER, LISTERS
from .tables import show_account, show_books, show_preview

T = TypeVar("T")


def _auth_feedback(terminal: Terminal, result: api.AuthResult) -> None:
    terminal.debug(
        {api.Verification.ONLINE: "在线认证完成", api.Verification.CACHED: "复用本地凭证", api.Verification.DEGRADED: "预检降级"}[result.verification]
    )
    terminal.warnings(result.warnings + result.view.warnings)


async def _prepare(auth: api.AuthProvider, query: Awaitable[T]) -> tuple[api.AuthResult, T]:
    """查询可以提前完成，也可能等待同一认证。任一失败都要收回另一个等待者。"""
    tasks = asyncio.ensure_future(auth()), asyncio.ensure_future(query)
    try:
        result, value = await asyncio.gather(*tasks)
        return result, value
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _details(
    args: Namespace, engine: api.KmdrEngine, terminal: Terminal, auth: api.AuthProvider, connection: api.ConnectionOptions
) -> api.BookDetails:
    book = None
    url = args.book_url
    if url is None:
        with terminal.busy("正在获取关注列表..."):
            page = await CATALOGERS.get(args, engine).catalog(api.CatalogRequest(connection=connection), auth)
        terminal.warnings(page.warnings)
        book = choose_book(page, terminal)
        url = book.url
    with terminal.busy(f"正在获取 '{book.name}' 的详细信息..." if book else "获取书籍信息..."):
        return await LISTERS.get(args, engine).list(api.ListRequest(url, book, connection), auth)


async def _stop(downloader: api.Downloader, batch_id: str) -> api.BatchResult:
    await downloader.cancel_batch(batch_id)
    return await downloader.wait(batch_id)


def _show_skip(terminal: Terminal, skipped: api.VolumeResult) -> None:
    name = literal(skipped.filename or skipped.volume.name)
    reason = {
        api.SkipReason.EXISTS: "已经存在，已跳过",
        api.SkipReason.DUPLICATE: "已有相同下载任务，已跳过",
    }.get(skipped.skip_reason, "已跳过")
    terminal.show(f"{name} {reason}", style="yellow")


async def wait_batch(downloader: api.Downloader, batch_id: str, terminal: Terminal, *, show_progress: bool = True) -> api.BatchResult:
    """观察结束不等于取消；只有整个命令被中断时才显式整批取消并等待。"""
    try:
        shown = None
        shown_warnings = set()
        if show_progress:
            try:
                shown = await render_batch(
                    downloader, batch_id, terminal.console, interactive=terminal.interactive, verbose=terminal.verbose, shown_warnings=shown_warnings
                )
            except Exception:
                # 展示失败不应让命令提前退出引擎作用域，从而中止仍在进行的批次。
                terminal.show("进度展示已停止，正在等待下载结果。")
        final = await downloader.wait(batch_id)
        if shown != final:
            terminal.show(summary_text(final.state, final.summary, final.first_failure))
        individual = {warning for volume in final.volumes for warning in volume.warnings}
        terminal.warnings(tuple(warning for warning in final.warnings if warning not in individual))
        for volume in final.volumes:
            # 入队后目标才出现的卷有自己的任务 ID；提交时已跳过的卷没有，不能重复提示。
            if volume.state is api.VolumeState.SKIPPED and volume.task_id is not None:
                _show_skip(terminal, volume)
            if volume.cancelled_by_failure:
                terminal.show(f"{literal(volume.volume.name)}：因同批失败取消")
            for warning in volume.warnings:
                if (volume.task_id, warning) not in shown_warnings:
                    terminal.show(f"{literal(volume.volume.name)}：{warning.value}")
        return final
    except (asyncio.CancelledError, KeyboardInterrupt):
        stopping = asyncio.create_task(_stop(downloader, batch_id))
        while not stopping.done():
            try:
                await asyncio.shield(stopping)
            except asyncio.CancelledError:
                continue
        stopping.result()
        raise


async def _download(args: Namespace, engine: api.KmdrEngine, terminal: Terminal) -> int:
    from .strategies import DOWNLOADER

    args = effective_download(args, await CONFIGURER.get(args, engine).read())
    if args.book_url is None:
        terminal.require_input("请用 -l 指定书籍链接")
    if args.volume is None:
        terminal.require_input("请用 -v 指定卷号或 all")
    connection = api.ConnectionOptions(args.proxy, args.fake_ua)
    auth_request = api.AuthRequest(for_download=True, connection=connection)
    async with api.shared_auth(AUTHENTICATOR.get(args, engine), auth_request) as auth:
        result, details = await _prepare(auth, _details(args, engine, terminal, auth, connection))
    _auth_feedback(terminal, result)
    terminal.debug(f"获取到 {len(details.volumes)} 卷")
    terminal.warnings(tuple(w for w in details.warnings if w is not api.Notice.INCOMPLETE_METADATA))
    if api.Notice.INCOMPLETE_METADATA in details.warnings:
        terminal.show("警告：部分卷缺少有效页数，按 0 页显示，仍可下载。", style="yellow")
    selection = PICKERS.get(args).pick(args, details, terminal)
    options = api.DownloadOptions(
        dest=args.dest,
        format=args.format,
        retry=args.retry,
        callback=args.callback,
        vip=args.vip,
        disable_multi_part=args.disable_multi_part,
        try_multi_part=args.try_multi_part,
        per_cred_ratio=args.per_cred_ratio,
        connection=connection,
    )
    downloader = DOWNLOADER.get(args, engine)
    with terminal.busy("同步凭证池状态...") if args.use_pool else nullcontext():
        plan = await downloader.plan(result.account, details, selection, options)
    view = plan.view
    terminal.debug(
        f"选择了 {len(view.selected)} 卷，待下载 {len(view.pending)} 卷；{view.strategy} · {view.format} · {'凭证池' if view.use_pool else '单账号'}"
    )
    if not view.selected:
        terminal.show("没有可下载的卷。", style="blue")
    if args.explain:
        terminal.warnings(plan.view.warnings)
        if view.check.insufficient and view.skipped:
            terminal.show(f"额度检查按全部选中卷计算（{view.check.required_mb:.2f} MB），预计消耗仅计待下载卷。")
        show_preview(terminal, plan.view)
        return 0
    terminal.warnings(tuple(warning for warning in plan.view.warnings if warning is not api.Notice.INSUFFICIENT))
    if not confirm_download(plan.view.check, terminal.console, interactive=terminal.interactive):
        return 0
    receipt = await downloader.submit(plan)
    # 回执会带回计划警告，终态又会汇总卷警告；只在最具体的位置显示一次。
    terminal.warnings(tuple(warning for warning in receipt.warnings if warning not in plan.view.warnings))
    # 以提交时复查的结果为准。没有创建任务的卷不会出现在进度行里，只在这里提示一次。
    for skipped in receipt.skipped:
        _show_skip(terminal, skipped)
    if receipt.batch_id is None:
        terminal.show(summary_text(api.BatchState.SUCCEEDED, receipt.summary))
        return 0
    if not terminal.rich and receipt.summary.selected > receipt.summary.skipped:
        terminal.show(f"保存位置：{literal(view.target_path)}")
    final = await wait_batch(downloader, receipt.batch_id, terminal)
    if final.first_failure:
        if final.first_failure.hint or final.first_failure.diagnostic:
            terminal.show(error_text(final.first_failure))
        return final.first_failure.code
    return 0 if final.state is api.BatchState.SUCCEEDED else 1


async def run(args: Namespace, *, console: Console, engine_factory=api.KmdrEngine) -> int:
    terminal = Terminal(console, args.mode == "interactive", args.verbose)
    if args.command is None:
        argument_parser().print_help()
        return 0
    if args.command == "version":
        terminal.show(__version__)
        return 0
    if args.command == "profile":
        args = Namespace(**{**vars(args), "command": "pool"})
    terminal.debug(f"kmdr {__version__} · {args.command}")
    startup = {"num_workers": args.num_workers} if args.command == "download" and args.num_workers is not None else {}
    async with engine_factory(**startup) as engine:
        if args.command == "login":
            request = api.AuthRequest(args.username, _password(args, terminal))
            with terminal.busy("正在连接站点并登录..."):
                result = await AUTHENTICATOR.get(args, engine).authenticate(request)
            show_account(terminal, result.view)
            _auth_feedback(terminal, result)
        elif args.command == "status":
            with terminal.busy("正在查询账号状态和额度..."):
                view = await ACCOUNT_MANAGER.get(args, engine).status(api.StatusRequest(api.ConnectionOptions(proxy=args.proxy)))
            show_account(terminal, view)
            terminal.warnings(view.warnings)
        elif args.command == "config":
            await _config(args, CONFIGURER.get(args, engine), terminal)
        elif args.command == "pool":
            await _pool(args, ACCOUNT_MANAGER.get(args, engine), terminal)
        elif args.command == "search":
            cataloger = CATALOGERS.get(args, engine)
            async with api.shared_auth(AUTHENTICATOR.get(args, engine), api.AuthRequest()) as auth:
                with terminal.busy("正在搜索..."):
                    result, page = await _prepare(auth, cataloger.catalog(api.CatalogRequest(args.keyword, args.page), auth))
            _auth_feedback(terminal, result)
            terminal.debug(f"搜索完成，本页获取到 {page.count} 本漫画")
            terminal.warnings(page.warnings)
            show_books(terminal, page, keyword=args.keyword)
        elif args.command == "download":
            return await _download(args, engine, terminal)
        else:
            raise api.BusinessError(12)
    return 0
