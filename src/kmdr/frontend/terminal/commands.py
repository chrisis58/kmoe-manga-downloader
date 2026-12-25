"""每条命令一个引擎作用域。Namespace 到此为止，组件仅接收业务请求。"""

import asyncio
from argparse import Namespace
from collections.abc import Awaitable
from typing import TypeVar

from rich.console import Console
from rich.prompt import Prompt

from kmdr import __version__
from kmdr import engine as api

from .arguments import argument_parser, effective_download
from .download import confirm_download, render_batch, summary_text
from .output import Terminal, error_text, literal
from .picker import PICKERS, choose_book
from .routes import ACCOUNT_MANAGER, AUTHENTICATOR, CATALOGERS, CONFIGURER, LISTERS
from .tables import show_account, show_books, show_config, show_pool, show_preview

T = TypeVar("T")


def _password(args: Namespace, terminal: Terminal) -> str:
    if args.password is not None:
        return args.password
    terminal.require_input("请用 -p 指定密码")
    return Prompt.ask("请输入密码", password=True, console=terminal.console)


async def _config(args: Namespace, configurer: api.Configurer, terminal: Terminal) -> None:
    # 保留 1.x 多操作的优先级，而不是按命令行出现顺序执行。
    if args.base_url is not None:
        result = await configurer.set_base_url(api.SetBaseUrlRequest(args.base_url))
    elif args.clear is not None:
        result = await configurer.clear(api.ClearRequest(args.clear))
    elif args.unset is not None:
        result = await configurer.unset(api.UnsetRequest(args.unset))
    elif args.set:
        pairs = []
        for option in args.set:
            key, separator, value = option.partition("=")
            if not separator:
                terminal.show("选项格式无效，应为 key=value，已忽略该项。", style="red")
                continue
            pairs.append((key.strip(), value.strip()))
        result = await configurer.set_options(api.SetOptionsRequest(tuple(pairs)))
    else:
        show_config(terminal, await configurer.read())
        return
    terminal.show("配置已更新" if result.changed else "配置未变更", style="green" if result.changed else "yellow")
    terminal.warnings(result.warnings)


async def _pool(args: Namespace, manager: api.AccountManager, terminal: Terminal) -> None:
    action = args.pool_command
    if action == "list":
        query = manager.refresh if args.refresh else manager.list
        with terminal.busy("同步凭证池状态..." if args.refresh else "读取凭证池..."):
            listing = await query(api.AccountListRequest(num_workers=args.num_workers))
        show_pool(terminal, listing)
        return
    if action == "add":
        request = api.AddAccountRequest(args.username, _password(args, terminal), args.order, args.note)
        result = await manager.add(request)
    elif action == "update":
        result = await manager.update(api.UpdateAccountRequest(args.username, args.order, args.note))
    elif action == "remove":
        result = await manager.remove(api.AccountRequest(args.username))
    elif action == "use":
        result = await manager.use(api.AccountRequest(args.username))
    else:
        raise api.BusinessError(12)
    if result.changed:
        terminal.show({"add": "已添加账号", "remove": "已移除账号", "use": "已切换默认账号", "update": "已更新账号"}[action], style="green")
    else:
        terminal.show("账号已存在" if action == "add" else "账号不存在或无需变更", style="yellow")
    terminal.warnings(result.warnings)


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


async def wait_batch(downloader: api.Downloader, batch_id: str, terminal: Terminal, *, show_progress: bool = True) -> api.BatchResult:
    """观察结束不等于取消；只有整个命令被中断时才显式整批取消并等待。"""
    try:
        shown = None
        if show_progress:
            try:
                shown = await render_batch(downloader, batch_id, terminal.console, interactive=terminal.interactive)
            except Exception:
                # 展示失败不应让命令提前退出引擎作用域，从而中止仍在进行的批次。
                terminal.show("进度展示已停止，正在等待下载结果。")
        final = await downloader.wait(batch_id)
        if shown != final:
            terminal.show(summary_text(final.state, final.summary, final.first_failure))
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
    terminal.warnings(result.warnings + result.view.warnings + details.warnings)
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
    plan = await downloader.plan(result.account, details, selection, options)
    if args.explain:
        terminal.warnings(plan.view.warnings)
        show_preview(terminal, plan.view)
        return 0
    terminal.warnings(tuple(warning for warning in plan.view.warnings if warning is not api.Notice.INSUFFICIENT))
    if not confirm_download(plan.view.check, terminal.console, interactive=terminal.interactive):
        return 0
    receipt = await downloader.submit(plan)
    # 回执会带回计划警告，终态又会汇总卷警告；只在最具体的位置显示一次。
    terminal.warnings(tuple(warning for warning in receipt.warnings if warning not in plan.view.warnings))
    if receipt.batch_id is None:
        terminal.show(summary_text(api.BatchState.SUCCEEDED, receipt.summary))
        return 0
    final = await wait_batch(downloader, receipt.batch_id, terminal)
    individual = {warning for volume in final.volumes for warning in volume.warnings}
    terminal.warnings(tuple(warning for warning in final.warnings if warning not in individual))
    for volume in final.volumes:
        if volume.cancelled_by_failure:
            terminal.show(f"{literal(volume.volume.name)}：因同批失败取消")
        for warning in volume.warnings:
            terminal.show(f"{literal(volume.volume.name)}：{warning.value}")
    if final.first_failure:
        if final.first_failure.hint or final.first_failure.diagnostic:
            terminal.show(error_text(final.first_failure))
        return final.first_failure.code
    return 0 if final.state is api.BatchState.SUCCEEDED else 1


async def run(args: Namespace, *, console: Console, engine_factory=api.KmdrEngine) -> int:
    terminal = Terminal(console, args.mode == "interactive")
    if args.command is None:
        argument_parser().print_help()
        return 0
    if args.command == "version":
        terminal.show(__version__)
        return 0
    if args.command == "profile":
        args = Namespace(**{**vars(args), "command": "pool"})
    if args.verbose:
        terminal.show(f"kmdr {__version__} · {args.command}")
    startup = {"num_workers": args.num_workers} if args.command == "download" and args.num_workers is not None else {}
    async with engine_factory(**startup) as engine:
        if args.command == "login":
            request = api.AuthRequest(args.username, _password(args, terminal))
            result = await AUTHENTICATOR.get(args, engine).authenticate(request)
            show_account(terminal, result.view)
            terminal.warnings(result.warnings + result.view.warnings)
        elif args.command == "status":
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
            terminal.warnings(result.warnings + result.view.warnings + page.warnings)
            show_books(terminal, page, keyword=args.keyword)
        elif args.command == "download":
            return await _download(args, engine, terminal)
        else:
            raise api.BusinessError(12)
    return 0
