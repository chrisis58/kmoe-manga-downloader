"""只向 Rich 内存终端提供虚构公开视图，不读取配置或调用站点。"""

import asyncio
from argparse import Namespace
from contextlib import asynccontextmanager
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from rich.cells import cell_len
from rich.console import Console

from kmdr import engine as api
from kmdr.frontend.terminal import download
from kmdr.frontend.terminal.arguments import argument_parser
from kmdr.frontend.terminal.commands import run
from kmdr.frontend.terminal.output import Terminal
from kmdr.frontend.terminal.picker import DefaultVolPicker, choose_book
from kmdr.frontend.terminal.tables import show_account, show_books, show_config, show_pool, show_preview, show_volumes
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

BOOK = BookInfo("1", "[red]示例[/red]", "https://books.invalid/c/1.htm", "作者甲", "连载中", "2026-01-02", ("hidden-tag",))
SECOND = BookInfo("2", "第二册", "/c/2.htm", "作者乙", "完结", "2026-04-12")
PAGE = api.CatalogPage((BOOK, SECOND), 2, 3)
VOLUMES = (
    VolInfo("a", "hidden-meta", False, VolumeType.VOLUME, 12, "[b]卷甲[/b]", 30, 3.5),
    VolInfo("b", "hidden-meta", True, VolumeType.EXTRA, 37, "卷乙", 28, 1.25),
)
DETAILS = api.BookDetails(BOOK, VOLUMES)
CONFIG = api.ConfigView("https://books.invalid", "[red]目录[/red]", "epub", 0, 3, "已设置", True)
ACCOUNT = api.AccountView(
    "fixture-a",
    "active",
    17.5,
    nickname="[b]读者[/b]",
    order=1,
    note="备注\x1b[2J",
    last_sync=1_770_000_000,
    user_quota=api.QuotaView(10, 20, 10, 2),
    vip_quota=api.QuotaView(7.5, 10, 2.5, 12),
)
EXPIRED = api.AccountView("fixture-b", "invalid", None, order=2, warnings=(api.Notice.REFRESH_FAILED,))
POOL = api.AccountListResult((EXPIRED, ACCOUNT), 98.75, (api.Notice.SAVE_FAILED,))
PREVIEW = api.DownloadPlanView(
    BOOK, VOLUMES, "[link=unsafe]目标[/link]", "epub", "refer", True, VOLUMES[:1], VOLUMES[1:], 3.5, api.QuotaCheck(4.75, None)
)


def memory(*, width=160, tty=True, interactive=True):
    console = Console(
        file=StringIO(),
        record=True,
        width=width,
        force_terminal=tty,
        force_interactive=tty,
        color_system="standard" if tty else None,
        no_color=False,
        legacy_windows=False,
        log_path=False,
    )
    return Terminal(console, interactive)


def test_search_command_links_only_absolute_public_book_and_escapes_content():
    auth = api.AuthResult(api.AccountRef(), api.Verification.ONLINE, ACCOUNT)
    components = {
        api.DefaultAuthenticator: SimpleNamespace(authenticate=AsyncMock(return_value=auth)),
        api.DefaultCataloger: SimpleNamespace(catalog=AsyncMock(return_value=PAGE)),
    }

    @asynccontextmanager
    async def factory():
        yield SimpleNamespace(get=components.__getitem__)

    term = memory()
    args = argument_parser().parse_args(["search", "[b]书[/b]", "-p", "2"])
    assert asyncio.run(run(args, console=term.console, engine_factory=factory)) == 0
    raw = term.console.file.getvalue()
    assert "\x1b]8;" in raw and BOOK.url in raw and "\x1b[36m" in raw
    assert "\x1b[32m" in raw and "\x1b[34m" in raw
    text = term.console.export_text()
    assert "搜索 '[b]书[/b]' 的结果" in text and "第 2/3 页" in text
    assert all(label in text for label in ("书名", "作者甲", "状态", BOOK.name, SECOND.url))
    assert "hidden-tag" not in raw and not term.console._live


@pytest.mark.parametrize("tty", [True, False])
def test_zero_pages_are_not_treated_as_unknown_totals(tty):
    term = memory(tty=tty)
    show_books(term, api.CatalogPage((), 1, 0), keyword="示例")
    assert "第 1/0 页" in " ".join(term.console.export_text().split())
    if tty:
        show_volumes(term, replace(DETAILS, volumes=(replace(VOLUMES[0], pages=0),)))
        text = term.console.export_text()
        assert "未知" not in text and " 0 " in text


def test_log_pool_includes_nickname_sync_order_and_empty_hint():
    term = memory(tty=False)
    show_pool(term, POOL)
    text = term.console.export_text()
    assert text.index("fixture-a") < text.index("fixture-b") and "昵称：[b]读者[/b]" in text
    assert "最后更新：2026-" in text and "最后更新：-" in text and "\x1b" not in text
    show_pool(term, api.AccountListResult((), None))
    assert "kmdr pool add" in term.console.export_text()


def test_selection_renders_original_columns_and_groups_by_type(monkeypatch):
    term = memory()
    replies = iter(["2", "2"])
    monkeypatch.setattr(download, "_stdin_is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: next(replies))
    assert choose_book(PAGE, term) is SECOND
    assert DefaultVolPicker().pick(Namespace(), DETAILS, term) == api.VolumeSelection(ids={"b"})
    text = term.console.export_text()
    for label in ("书籍列表", "序号", "最后更新", "2026-04-12", "请选择要下载的书籍序号", "可用卷列表", "卷名", "索引", "卷类型", "页数", "大小(MB)"):
        assert label in text
    assert "请选择要下载的卷序号" in text and "'1-3,4-6'" in text
    assert "3.50" in text and "37" in text and "hidden-meta" not in text
    assert "├" in text.split(VOLUMES[0].name)[1].split(VOLUMES[1].name)[0]


def test_pool_and_account_use_supplied_quotas_and_display_warnings():
    term = memory()
    show_account(term, ACCOUNT)
    show_pool(term, POOL)
    text = term.console.export_text()
    assert "当前登录为 [b]读者[/b]" in text and "VIP：剩余 7.50 MB" in text and "每月 2 日重置" in text
    assert all(label in text for label in ("凭证池状态", "Order", "用户名", "昵称", "剩余额度", "配额刷新日", "状态", "最后更新", "备注"))
    assert text.index("fixture-a") < text.index("fixture-b")
    assert "2 日 / 12 日(VIP)" in text and "2026-" in text and "未知" in text
    assert "正常" in text and "失效" in text and "账号刷新失败" in text and "保存失败" in text
    assert "剩余可用总额度: 98.75 MB" in text and "╭" in text
    raw = term.console.file.getvalue()
    assert "\x1b[1;36m" in raw and "\x1b[1;31m" in raw and "\x1b[2J" not in raw
    show_pool(term, api.AccountListResult((), None, (api.Notice.SAVE_FAILED,)))
    empty = term.console.export_text()
    assert "kmdr pool add" in empty and "保存失败" in empty


def test_config_groups_and_preview_panels_never_parse_metadata():
    term = memory()
    show_config(term, CONFIG)
    show_preview(term, PREVIEW)
    text = term.console.export_text()
    assert all(label in text for label in ("当前 Kmdr 配置项", "下载配置", "应用配置", "镜像地址", "[red]目录[/red]", "proxy", "callback"))
    assert text.count("已设置") == 2
    assert all(label in text for label in ("下载计划预估", BOOK.name, "目标路径", PREVIEW.target_path, "预计消耗：3.50 MB", "可用额度：未知"))
    assert any("待下载列表" in line and "已存在列表" in line for line in text.splitlines())
    assert "hidden-meta" not in text and "\x1b]8;" not in term.console.file.getvalue()


@pytest.mark.parametrize("width", [24, 40, 80, 120])
def test_content_fits_terminal_and_keeps_selection_fields(width):
    term = memory(width=width)
    show_books(term, PAGE)
    show_volumes(term, DETAILS)
    show_config(term, CONFIG)
    show_pool(term, POOL)
    show_preview(term, PREVIEW)
    text = term.console.export_text()
    assert all(cell_len(line) <= width for line in text.splitlines())
    assert all(label in text for label in ("序号", "卷乙", "37", "1.25", "镜像地址", "fixture-a", "未知"))
    if width < 50:
        assert "序号：2" in text and "索引：37" in text


def test_long_titles_leave_room_for_dates_and_volume_indices():
    term = memory(width=80)
    long_title = "虚构书名" * 60
    show_books(term, api.CatalogPage((replace(BOOK, name=long_title),)))
    show_volumes(term, api.BookDetails(BOOK, (replace(VOLUMES[1], name=long_title),)))
    text = term.console.export_text()
    assert "2026-01-02" in text and "连载中" in text
    assert "37" in text and "1.25" in text and "番外篇" in text
    assert all(cell_len(line) <= 80 for line in text.splitlines())


@pytest.mark.parametrize("tty,interactive", [(True, False), (False, True)])
def test_log_or_redirected_output_stays_plain(tty, interactive):
    term = memory(tty=tty, interactive=interactive)
    with term.busy("仅交互可见"):
        show_books(term, PAGE, keyword="关键字")
    show_pool(term, POOL)
    show_account(term, ACCOUNT)
    show_config(term, CONFIG)
    show_preview(term, PREVIEW)
    text = term.console.export_text()
    assert all(
        label in text for label in ("第 2/3 页，共 2 本", BOOK.url, "活跃账号可用额度合计：98.75 MB", "账号：fixture-a", "retry = 0", "已有：卷乙")
    )
    assert not any(label in text for label in ("仅交互可见", "当前 Kmdr 配置项", "凭证池状态", "┏", "╭"))
