"""配置与凭证池的终端交互。校验、保存和账号刷新由公开组件完成。"""

from argparse import Namespace
from dataclasses import replace
from os.path import isabs

from rich.console import Group
from rich.live import Live
from rich.prompt import Prompt
from rich.spinner import Spinner

from kmdr import engine as api

from .output import Terminal
from .tables import pool_table, show_config, show_pool

# 只回显已知名称；不展示原始参数、被拒绝的键名、代理或回调值。
_DISPLAY_KEYS = frozenset(("dest", "format", "num_workers", "retry", "proxy", "callback"))


def _password(args: Namespace, terminal: Terminal) -> str:
    if args.password is not None:
        return args.password
    terminal.require_input("请在交互终端输入密码")
    return Prompt.ask("请输入密码", password=True, console=terminal.console)


async def _set_options(options: list[str], configurer: api.Configurer, terminal: Terminal) -> api.OperationResult:
    pairs = []
    for option in options:
        key, separator, value = option.partition("=")
        if not separator:
            terminal.show("选项格式无效，应为 key=value，已忽略该项。", style="red")
            continue
        pairs.append((key.strip(), value.strip()))

    # 保留重复键和原顺序，一次提交。发生校验错误时由引擎说明实际保存的前缀。
    result = await configurer.set_options(api.SetOptionsRequest(tuple(pairs)))
    for key, value in pairs:
        if key in _DISPLAY_KEYS:
            terminal.show(f"已设置配置：{key}")
        if key == "dest" and not isabs(value):
            terminal.show("警告：目标目录为相对路径，建议使用绝对路径，以免更换工作目录后保存位置改变。", style="yellow")
    return result


async def _config(args: Namespace, configurer: api.Configurer, terminal: Terminal) -> None:
    # 保留 1.x 多操作的优先级，而不是按命令行出现顺序执行。
    if args.base_url is not None:
        result = await configurer.set_base_url(api.SetBaseUrlRequest(args.base_url))
    elif args.clear is not None:
        result = await configurer.clear(api.ClearRequest(args.clear))
    elif args.unset is not None:
        result = await configurer.unset(api.UnsetRequest(args.unset))
    elif args.set:
        result = await _set_options(args.set, configurer, terminal)
    else:
        show_config(terminal, await configurer.read())
        return
    terminal.show("配置已更新" if result.changed else "配置未变更", style="green" if result.changed else "yellow")
    terminal.warnings(result.warnings)


async def _add(args: Namespace, manager: api.AccountManager, terminal: Terminal) -> api.OperationResult:
    request = api.AddAccountRequest(args.username, args.password, args.order, args.note)
    if request.password is None:
        # 组件先在本地查重，只有确实缺少密码时才提示。不能用可能触发联网刷新的 list 查重。
        try:
            return await manager.add(request)
        except api.BusinessError as error:
            if error.code != 43:
                raise
        request = replace(request, password=_password(args, terminal))
    with terminal.busy("正在连接并验证账号..."):
        return await manager.add(request)


async def _list(args: Namespace, manager: api.AccountManager, terminal: Terminal) -> None:
    request = api.AccountListRequest(num_workers=args.num_workers)
    if terminal.rich and args.refresh:
        # 回调只追加只读快照。由 Live 以固定频率绘制，避免并发完成时逐个阻塞网络协程。
        completed: list[api.AccountView] = []
        spinner = Spinner("dots", text="同步凭证池状态...")

        def render():
            return Group(spinner, pool_table(terminal, tuple(completed))) if completed else spinner

        with Live(console=terminal.console, get_renderable=render, transient=True, redirect_stdout=False, redirect_stderr=False):
            listing = await manager.refresh(replace(request, on_refresh=completed.append))
    else:
        query = manager.refresh if args.refresh else manager.list
        with terminal.busy("同步凭证池状态..." if args.refresh else "读取凭证池..."):
            listing = await query(request)
    show_pool(terminal, listing)


async def _pool(args: Namespace, manager: api.AccountManager, terminal: Terminal) -> None:
    action = args.pool_command
    if action == "list":
        await _list(args, manager, terminal)
        return
    if action == "add":
        result = await _add(args, manager, terminal)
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
