"""只展示公开视图；不解释外部文本中的标记、控制符或异常链。"""

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Union
from urllib.parse import urlencode

from rich.console import Console
from rich.text import Text

from kmdr import __version__
from kmdr.engine import AccountListResult, AccountView, BusinessError, CatalogPage, ConfigView, DownloadPlanView, ErrorInfo, Notice

from . import download


def literal(value: object) -> str:
    return "".join(char if char.isprintable() else " " for char in str(value))


@dataclass
class Terminal:
    console: Console
    interactive: bool
    verbose: bool = False

    @property
    def rich(self) -> bool:
        return download._interactive(self.console, self.interactive)

    def busy(self, message: str):
        """不在重定向或日志输出中显示等待动画。只在单次请求期间使用，避免嵌套 Live。"""
        return self.console.status(Text(literal(message))) if self.rich else nullcontext()

    def require_input(self, hint: str) -> None:
        if not (self.rich and download._stdin_is_interactive()):
            error = BusinessError(43)
            error.hint = hint
            raise error

    def show(self, text: Union[str, Text], *, style: str = "") -> None:
        if not self.rich:
            download.log_lines(self.console, str(text))
            return
        if isinstance(text, Text):
            self.console.print(Text(text.plain) if self.console.no_color else text)
        else:
            self.console.print(Text(text, style=style))

    def debug(self, message: str) -> None:
        if self.verbose:
            self.show(f"DEBUG: {literal(message)}", style="dim")

    def warnings(self, notices: tuple[Notice, ...]) -> None:
        for notice in dict.fromkeys(notices):
            self.show(f"警告：{notice.value}", style="yellow")


def error_text(info: ErrorInfo) -> str:
    text = f"错误 [{info.code}] {literal(info.reason)}"
    if info.diagnostic:
        text += f"（{literal(info.diagnostic)}）"
    if info.hint:
        text += f"。{literal(info.hint)}"
    if info.code == 53 and info.diagnostic:
        query = urlencode({"template": "page_structure_change.yml", "app-version": __version__, "error-output": info.diagnostic})
        text += f"\n感谢反馈页面解析问题：\nhttps://github.com/chrisis58/kmoe-manga-downloader/issues/new?{query}"
    return text


def mb(value: Optional[float]) -> str:
    return "未知" if value is None else f"{value:.2f} MB"


def quota_lines(view: AccountView) -> list[str]:
    lines = []
    for kind, quota in (("普通", view.user_quota), ("VIP", view.vip_quota)):
        if quota is not None:
            lines.append(f"{kind}：剩余 {mb(quota.remaining_mb)}，已用 {mb(quota.used_mb)}，总计 {mb(quota.total_mb)}")
            if quota.reset_day is not None:
                lines[-1] += f"，每月 {quota.reset_day} 日重置"
    return lines


def account_text(view: AccountView) -> str:
    name = literal(view.username or view.nickname or "当前账号")
    title = f"账号：{name}（{literal(view.status)}）  可用额度：{mb(view.available_mb)}"
    return "\n".join([title, *quota_lines(view)])


def last_sync(timestamp: Optional[float]) -> str:
    if not timestamp:
        return "-"
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return "-"


def pool_text(result: AccountListResult) -> str:
    lines = [f"凭证池：{len(result.accounts)} 个账号，活跃账号可用额度合计：{mb(result.total_available_mb)}"]
    if not result.accounts:
        lines.append("凭证池为空，请先使用 'kmdr pool add' 命令添加凭证。")
    for view in sorted(result.accounts, key=lambda item: (item.order is None, item.order)):
        lines.append(f"{account_text(view)}  优先级：{view.order if view.order is not None else '-'}  备注：{literal(view.note or '-')}")
        lines.append(f"昵称：{literal(view.nickname or '-')}  最后更新：{last_sync(view.last_sync)}")
        lines.extend(f"警告：{notice.value}" for notice in view.warnings)
    lines.extend(f"警告：{notice.value}" for notice in result.warnings)
    return "\n".join(lines)


def config_items(view: ConfigView):
    for key in ("dest", "format", "num_workers", "retry"):
        value = getattr(view, key)
        if value is not None:
            yield key, literal(value)
    if view.proxy_display:
        yield "proxy", literal(view.proxy_display)
    if view.callback_configured:
        yield "callback", "已设置"


def config_text(view: ConfigView) -> str:
    return "\n".join([f"镜像地址：{literal(view.base_url)}", *(f"{key} = {value}" for key, value in config_items(view))])


def catalog_text(result: CatalogPage) -> str:
    pages = result.total_pages if result.total_pages is not None else "?"
    title = f"第 {result.page}/{pages} 页" if result.page is not None else "关注列表"
    lines = [f"{title}，共 {result.count} 本"]
    for index, book in enumerate(result.books, 1):
        lines.append(
            f"{index}. {literal(book.name)}  {literal(book.author)}  {literal(book.status)}  {literal(book.last_update)}  {literal(book.url)}"
        )
    return "\n".join(lines)


def preview_text(view: DownloadPlanView) -> str:
    return "\n".join(
        [
            f"《{literal(view.book.name)}》下载计划：{literal(view.format)}，{literal(view.strategy)}，{'凭证池' if view.use_pool else '当前账号'}",
            f"保存位置：{literal(view.target_path)}",
            f"选中 {len(view.selected)}，待下载 {len(view.pending)}，已有 {len(view.skipped)}",
            f"预计消耗：{mb(view.estimate_mb)}，可用额度：{mb(view.check.available_mb)}",
            *(f"待下载：{literal(volume.name)}（{mb(volume.size)}）" for volume in view.pending),
            *(f"已有：{literal(volume.name)}" for volume in view.skipped),
        ]
    )
