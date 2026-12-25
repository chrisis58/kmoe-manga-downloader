"""交互终端的 1.4 风格视图。所有可变文字均作为 Text 渲染，不解释为标记。"""

from datetime import datetime
from typing import Optional

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.style import Style
from rich.table import Column, Table
from rich.text import Text

from kmdr.engine import AccountListResult, AccountView, BookDetails, CatalogPage, ConfigView, DownloadPlanView

from .output import Terminal, account_text, catalog_text, config_items, config_text, literal, mb, pool_text, preview_text, quota_lines


class _Rows:
    """窄屏按记录纵向展示，避免压扁序号、金额或中文列名。"""

    def __init__(self, terminal: Terminal, title: Text, *columns: Column, minimum: int, rounded: bool = False, headers: bool = True):
        self.columns = columns
        self.compact = terminal.console.width < minimum
        self.table = Table(
            *(columns if not self.compact else [Column(overflow="fold")]),
            title=title,
            show_header=headers and not self.compact,
            show_lines=self.compact,
            box=box.ROUNDED if rounded else box.HEAVY_HEAD,
            header_style="bold blue",
            expand=rounded or self.compact,
            padding=(0, 0 if terminal.console.width < 24 or (rounded and not self.compact and terminal.console.width < 96) else 1),
        )

    def add(self, *values) -> None:
        cells = [value if isinstance(value, Text) else Text(literal(value)) for value in values]
        if not self.compact:
            self.table.add_row(*cells)
            return
        record = Text()
        for column, cell in zip(self.columns, cells):
            if not cell.plain:
                continue
            if record.plain:
                record.append("\n")
            if column.header:
                record.append(f"{column.header}：", style="bold blue")
            cell.stylize_before(column.style)
            record.append_text(cell)
        self.table.add_row(record)


def show_books(terminal: Terminal, page: CatalogPage, *, keyword: Optional[str] = None) -> None:
    if not terminal.rich:
        terminal.show(catalog_text(page))
        return
    if keyword is None:
        rows = _Rows(
            terminal,
            Text("书籍列表", style="table.title"),
            Column("序号", style="dim", width=4, justify="center"),
            Column("书名", style="cyan", no_wrap=True, max_width=max(12, terminal.console.width - 42)),
            Column("作者", style="green"),
            Column("最后更新", style="yellow"),
            Column("状态", style="blue"),
            minimum=56,
        )
        for index, book in enumerate(page.books, 1):
            rows.add(index, book.name, book.author, book.last_update, book.status)
    else:
        rows = _Rows(
            terminal,
            Text(f"搜索 '{literal(keyword)}' 的结果 [第 {page.page or 1}/{page.total_pages or '?'} 页]", style="table.title"),
            Column("书名", style="cyan"),
            Column("作者", style="green"),
            Column("状态", style="blue"),
            minimum=36,
        )
        for book in page.books:
            # 只有引擎已校验的绝对书页链接可成为终端超链接；相对路径不推测镜像。
            name = Text(literal(book.name))
            if book.url.startswith(("https://", "http://")) and book.url.isprintable():
                name.stylize(Style(link=book.url))
            else:
                name.append(f"\n{literal(book.url)}", style="dim")
            rows.add(name, book.author, book.status)
    terminal.console.print(rows.table)


def show_volumes(terminal: Terminal, details: BookDetails) -> None:
    rows = _Rows(
        terminal,
        Text("可用卷列表", style="table.title"),
        Column("序号", style="dim", width=4, justify="center"),
        Column("卷名", style="cyan", no_wrap=True, min_width=20, max_width=max(20, terminal.console.width - 48)),
        Column("索引", style="blue", justify="center"),
        Column("卷类型", style="green", justify="center"),
        Column("页数", style="blue", justify="right"),
        Column("大小(MB)", style="yellow", justify="right"),
        minimum=68,
    )
    last = None
    for index, volume in enumerate(details.volumes, 1):
        if last is not None and last != volume.vol_type:
            rows.table.add_section()
        rows.add(index, volume.name, volume.index, volume.vol_type.value, volume.pages, f"{volume.size:.2f}")
        last = volume.vol_type
    terminal.console.print(rows.table)


def show_config(terminal: Terminal, view: ConfigView) -> None:
    if not terminal.rich:
        terminal.show(config_text(view))
        return
    rows = _Rows(
        terminal,
        Text("当前 Kmdr 配置项", style="green"),
        Column(style="magenta", min_width=10, no_wrap=True),
        Column(style="cyan", min_width=10, no_wrap=True),
        Column(min_width=20, overflow="fold"),
        minimum=52,
        headers=False,
    )
    for i, (key, value) in enumerate(config_items(view)):
        rows.add("下载配置" if i == 0 else "", key, value)
        rows.table.add_section()
    rows.add("应用配置", "镜像地址", view.base_url or "未设置")
    terminal.console.print(rows.table)


def _status(view: AccountView) -> Text:
    label, style = {
        "active": ("正常", "bold green"),
        "invalid": ("失效", "bold red"),
        "quota_exceeded": ("配额耗尽", "yellow"),
        "disabled": ("禁用", "dim white"),
        "temporarily": ("临时", "cyan"),
    }.get(view.status, (literal(view.status), "cyan"))
    return Text(label, style=style)


def show_account(terminal: Terminal, view: AccountView) -> None:
    if not terminal.rich:
        terminal.show(account_text(view))
        return
    name = literal(view.nickname or view.username or "当前账号")
    title = Text.assemble("\n当前登录为 ", (name, "bold cyan"), "（", _status(view), "）\n")
    terminal.console.print(title)
    terminal.show(f"可用额度：{mb(view.available_mb)}")
    for line in quota_lines(view):
        terminal.show(line)


def _last_sync(timestamp: Optional[float]) -> str:
    if not timestamp:
        return "-"
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return "-"


def _reset_days(view: AccountView) -> str:
    if not view.quota_known:
        return "未知"
    days = []
    for quota, suffix in ((view.user_quota, ""), (view.vip_quota, "(VIP)")):
        if quota is not None and quota.reset_day is not None:
            days.append(f"{quota.reset_day} 日{suffix}")
    return " / ".join(days) or "未知"


def show_pool(terminal: Terminal, result: AccountListResult) -> None:
    if not terminal.rich:
        terminal.show(pool_text(result))
        return
    if not result.accounts:
        terminal.show("凭证池为空，请先使用 'kmdr pool add' 命令添加凭证。")
        terminal.warnings(result.warnings)
        return
    rows = _Rows(
        terminal,
        Text("凭证池状态", style="table.title"),
        Column("Order", justify="center", style="dim", width=6),
        Column("用户名", justify="center", style="magenta", overflow="fold"),
        Column("昵称", justify="center", style="green"),
        Column("剩余额度", justify="center"),
        Column("配额刷新日", justify="center"),
        Column("状态", justify="center", overflow="fold"),
        Column("最后更新", justify="center", style="dim", width=22 if terminal.console.width >= 96 else 10),
        Column("备注", justify="center", style="dim italic"),
        minimum=72,
        rounded=True,
    )
    for view in sorted(result.accounts, key=lambda item: (item.order is None, item.order)):
        status = _status(view)
        for warning in view.warnings:
            status.append(f"\n警告：{warning.value}", style="yellow")
        rows.add(
            view.order if view.order is not None else "-",
            view.username or "-",
            view.nickname or "-",
            f"{view.available_mb:.1f} MB" if view.quota_known else "未知",
            _reset_days(view),
            status,
            _last_sync(view.last_sync),
            view.note or "-",
        )
    terminal.console.print(rows.table)
    terminal.show(f"剩余可用总额度: {mb(result.total_available_mb)}")
    terminal.warnings(result.warnings)


def _columns(terminal: Terminal, *items) -> None:
    if len(items) < 2 or terminal.console.width < 60:
        for item in items:
            terminal.console.print(item)
        return
    grid = Table.grid(padding=(0, 2), expand=True)
    for _ in items:
        grid.add_column(ratio=1)
    grid.add_row(*items)
    terminal.console.print(grid)


def show_preview(terminal: Terminal, view: DownloadPlanView) -> None:
    if not terminal.rich:
        terminal.show(preview_text(view))
        return
    title = Text(f"下载计划预估：{literal(view.book.name)}", style="bold", justify="center")
    terminal.console.print(Panel(title, box=box.HEAVY))
    terminal.console.print(Text.assemble("\n • ", ("目标路径：", "bold"), (literal(view.target_path), "cyan")))
    _columns(
        terminal,
        Group(
            Text(f" • 下载格式：{literal(view.format).upper()} · {literal(view.strategy)} · {'凭证池' if view.use_pool else '当前账号'}"),
            Text(f" • 需要下载：{len(view.pending)} 卷"),
            Text(f" • 跳过现存：{len(view.skipped)} 卷"),
        ),
        Group(Text(f" • 预计消耗：{mb(view.estimate_mb)}"), Text(f" • 可用额度：{mb(view.check.available_mb)}")),
    )
    panels = []
    if view.pending:
        pending = Group(*(Text.assemble(" • ", (literal(v.name), "bold"), (f" ({mb(v.size)})", "cyan")) for v in view.pending))
        panels.append(Panel(pending, title="待下载列表", border_style="cyan"))
    if view.skipped:
        skipped = Group(*(Text(f" • {literal(v.name)}", style="italic") for v in view.skipped))
        panels.append(Panel(skipped, title="已存在列表", border_style="dim"))
    if panels:
        terminal.console.print()
        _columns(terminal, *panels)
