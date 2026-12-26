"""书目、详情和卷数据的站点格式解析。"""

import math
import re
from dataclasses import dataclass
from datetime import date
from html import unescape
from typing import Optional

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.exceptions import ParserRejectedMarkup

from ._scripts import calls, description_markup, literal, script_blocks
from ._urls import http_origin, split_url
from .errors import ResponseParseError, SiteRejected
from .models import BookInfo, IncompleteRows, VolInfo, VolumeType

_BOOK_PATH = re.compile(r"(?:/|\./)?(?:m/)?c/([a-zA-Z0-9]+)\.htm")
_SEARCH_TAGS = ("日語", "英文", "完結", "停更")
_DETAIL_TAGS = {
    "logo_r15": "R15",
    "logo_r18": "R18",
    "logo_jpn": "日文",
    "logo_eng": "英文",
    "logo_hd": "HD",
    "logo_color2": "全彩",
    "logo_color": "彩色",
    "logo_rtl": "點左翻頁",
}
_VOLUME_TYPES = {"單行本": VolumeType.VOLUME, "番外篇": VolumeType.EXTRA, "話": VolumeType.SERIALIZED}
_HIDDEN = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_ACCESS_PROMPT = re.compile(
    r"(?:[請请]先?|需要?|尚未|未|必[須须])?(?:登[入錄录陸陆]|[註注][冊册])"
    r"(?:[後后]?[,，]?(?:才可|才能|即可|方可|才|可|以|再)?(?:查看|[閱阅][讀读]|[顯显]示|[瀏浏][覽览]|看)"
    r"(?:完整|本[書书])?(?:[簡简]介|介[紹绍]|[內内]容|全文|詳情|详情)?)?"
    r"|[請请].{0,24}(?:[訪访][問问]|前往|[瀏浏][覽览]|查看(?:完整)?[簡简]介|[開开][啟启]JavaScript).{0,40}"
    r"|(?:[無无沒没]有?[權权]限|[點点][擊击].{0,6}(?:查看|展開|展开)).{0,24}"
)
_LABEL = re.compile(
    r"(作\s*者|(?:[連连]\s*[載载]\s*)?[狀状]\s*[態态]|地\s*[區区]|[語语]\s*言|更\s*新(?:\s*[時时]\s*[間间])?"
    r"|[維维]\s*[護护](?:\s*者)?|[掃扫]\s*[圖图](?:\s*者)?|出\s*版(?:\s*社)?|年\s*份|[類类]\s*型|分\s*[類类]|[標标]\s*[籤签]|[進进]\s*度)\s*[:：]"
)


@dataclass(frozen=True)
class SearchPage:
    books: tuple[BookInfo, ...]
    page: int
    total_pages: int


@dataclass(frozen=True)
class BookDetails:
    book: BookInfo
    volumes: tuple[VolInfo, ...]


def book_id(url: str) -> str:
    """只识别书页路径，原链接（包括后缀）并不因此成为可公开的地址。"""
    try:
        parsed = split_url(url)
        if parsed.scheme or url.startswith("//"):
            http_origin(parsed, default_scheme="https")
        match = _BOOK_PATH.fullmatch(parsed.path)
        if match:
            return match[1]
    except ValueError:
        pass
    raise ResponseParseError("BOOK_URL_INVALID", "无法识别书页链接。")


def parse_search(html: str, page: int) -> SearchPage:
    scripts, truncated = script_blocks(html)
    if truncated:
        raise ResponseParseError("SEARCH_RESPONSE_INVALID", "搜索结果页有未闭合的脚本。")
    if not scripts and not html.lstrip().startswith("<"):
        scripts = [html]
    invalid = ResponseParseError("SEARCH_RESPONSE_INVALID", "无法识别搜索结果页。")
    books = []
    total_pages = None
    for script in scripts:
        for call, args in calls(script, "disp_divpage", "disp_divinfo"):
            if args is None:
                raise invalid
            if call == "disp_divpage":
                if len(args) < 3 or literal(args[0]) is None or literal(args[1]) is None:
                    raise invalid
                total = literal(args[2])
                if total is None or not re.fullmatch(r"[0-9]+", total):
                    raise invalid
                try:
                    total_pages = int(total)
                except ValueError:
                    raise invalid from None
                continue
            fields = [literal(arg) for arg in args[1:]]
            if len(fields) != 12 or None in fields:
                raise invalid
            link, _, _, tag1, tag2, tag3, tag4, _, title, author, status, updated = fields
            name = unescape(re.sub(r"<[^>]+>", "", title)).strip()
            if not name:
                raise ResponseParseError("SEARCH_BOOK_NAME_MISSING", "搜索结果缺少书名。")
            tags = tuple(tag for n, tag in enumerate(_SEARCH_TAGS) if (tag1, tag2, tag3, tag4)[n] == "")
            books.append(BookInfo(book_id(link), name, link, author, f"{status} {updated}".strip(), updated, tags))
    if total_pages is None and not books:
        raise invalid
    return SearchPage(tuple(books), page, total_pages if total_pages is not None else 1)


def parse_followed(html: str) -> tuple[BookInfo, ...]:
    rows = BeautifulSoup(html, "html.parser").find_all("tr", style="height:36px;")
    if not rows:
        raise ResponseParseError("FOLLOW_ROWS_MISSING", "无法识别关注列表记录。")
    books = []
    skipped = 0
    for row in rows:
        cells = row.find_all("td")
        if len(cells) >= 2:
            name = cells[1].get_text(strip=True)
            if name == "書名":
                continue
            link = cells[1].find("a", href=True)
            if isinstance(link, Tag) and name:
                href = link["href"]
                try:
                    identifier = book_id(href)
                except ResponseParseError:
                    pass
                else:
                    books.append(
                        BookInfo(
                            identifier,
                            name,
                            href,
                            cells[2].get_text(strip=True) if len(cells) >= 3 else "",
                            cells[-1].get_text(strip=True) if len(cells) >= 5 else "",
                            cells[-2].get_text(strip=True) if len(cells) >= 5 else "",
                        )
                    )
                    continue
        skipped += 1
    if skipped and not books:
        raise ResponseParseError("FOLLOW_BOOKS_UNRESOLVABLE", "关注列表记录均无有效书页链接。")
    return IncompleteRows(books) if skipped else tuple(books)


def _hidden(tag: Tag) -> bool:
    return (
        tag.name in {"script", "style", "template", "noscript", "iframe", "object", "svg"}
        or tag.has_attr("hidden")
        or tag.get("aria-hidden", "").lower() == "true"
        or any(name in {"hidden", "hide", "d-none"} for name in tag.get("class", ()))
        or bool(_HIDDEN.search(tag.get("style", "")))
    )


def _visible_text(root: Tag, *, metadata: bool = False) -> str:
    """读取正文，不改动随后解析卷标识所用的文档。资料区用空字符保留相邻作者链接的边界。"""
    parts = []

    def visit(tag: Tag, depth: int):
        if depth > 64 or _hidden(tag) or (metadata and "text_bglight_big" in tag.get("class", ())):
            return
        if tag.name in {"br", "p", "div", "li", "tr", "hr"}:
            separator = "\n"
        elif metadata and tag.name == "a":
            separator = "\0"
        else:
            separator = ""
        parts.append(separator)
        for child in tag.children:
            if isinstance(child, Tag):
                visit(child, depth + 1)
            elif type(child) is NavigableString:
                text = _CONTROLS.sub("", child)
                parts.append(re.sub(r"\s+", " ", text) if metadata else text)
        parts.append(separator)

    if not any(_hidden(parent) for parent in root.parents):
        visit(root, 0)
    return "".join(parts)


def _metadata(page: BeautifulSoup) -> dict[str, str]:
    fields = {}
    authors = []
    for cell in page.select("td.author"):
        for line in _visible_text(cell, metadata=True).splitlines():
            parts = _LABEL.split(line)
            for label, raw in zip(parts[1::2], parts[2::2]):
                label = "".join(label.split())
                value = raw.strip(" \0|｜,，、;；")
                if not value or value in {"-", "--", "...", "…"}:
                    continue
                if label == "作者":
                    authors.extend(name.strip() for name in re.split(r"[\0,，、;；/]+", value) if name.strip())
                elif label.startswith("更新") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                    try:
                        fields.setdefault("last_update", date.fromisoformat(value).isoformat())
                    except ValueError:
                        pass  # 不用出版年份或无法辨认的日期代替更新时间。
                elif label.startswith("地"):
                    fields.setdefault("region", value.replace("\0", ""))
                elif label.startswith(("語", "语")):
                    fields.setdefault("language", value.replace("\0", ""))
                elif label.endswith(("態", "态")):
                    fields.setdefault("status", value.replace("\0", ""))
    if authors:
        fields["author"] = "、".join(authors)
    return fields


def _description_text(root: Tag) -> str:
    lines = (" ".join(line.split()) for line in _visible_text(root).splitlines())
    text = "\n".join(line for line in lines if line)
    compact = "".join(text.split()).strip("。.!！…")
    if not compact or re.fullmatch(r"(?:正在)?(?:載入|载入|加載|加载)中?|(?:暫無|暂无|尚無|尚无)(?:簡介|简介|介紹|介绍)?", compact):
        return ""
    if _ACCESS_PROMPT.fullmatch(compact):
        return ""
    return text


def _description(page: BeautifulSoup) -> str:
    containers = page.select("#div_desc_content")
    if len(containers) > 1:
        return ""
    if containers:
        text = _description_text(containers[0])
        if text:
            return text
    markup = description_markup(
        script.string or ""
        for script in page.find_all("script", src=False)
        if script.get("type", "").lower() in {"", "text/javascript", "application/javascript"}
        and not any(_hidden(parent) for parent in script.parents)
    )
    # html.parser 会把未闭合的注释或标签尾部交还为普通文本，不能将其当成简介。
    if not markup or markup.rfind("<!--") > markup.rfind("-->") or re.search(r"<[!/?a-zA-Z][^<>]*$", markup):
        return ""
    try:
        return _description_text(BeautifulSoup(f"<div>{markup}", "html.parser"))
    except (ParserRejectedMarkup, AssertionError, ValueError):
        return ""  # 损坏的可选片段不能影响列卷。


def parse_book(page: BeautifulSoup, url: str, known: Optional[BookInfo]) -> BookInfo:
    title = page.select_one("font.text_bglight_big")
    name = title.get_text() if title is not None else ""
    if not name.strip():
        raise ResponseParseError("BOOK_NAME_MISSING", "书籍详情页缺少书名。")
    if "為符合要求，此書內容已屏蔽" in name:
        raise SiteRejected("BOOK_RESTRICTED", "书籍内容被站点屏蔽。")
    element = page.select_one("input[name=bookid]")
    if element is None:
        raise ResponseParseError("BOOK_ID_INPUT_MISSING", "书籍详情页缺少书籍 ID 元素。")
    identifier = element.get("value")
    if not isinstance(identifier, str) or not identifier.strip():
        raise ResponseParseError("BOOK_ID_VALUE_INVALID", "书籍详情页的书籍 ID 无效。")
    tags = tuple(
        _DETAIL_TAGS[img.get("id")]
        for img in page.select(".author > img")
        if img.get("id") in _DETAIL_TAGS and not re.search(r"display\s*:\s*none\b", img.get("style", ""), re.I)
    )
    fields = {"author": "", "status": "", "last_update": "", **_metadata(page)}
    if known is not None:
        for key in ("author", "status", "last_update", "region", "language", "description"):
            value = getattr(known, key)
            if type(value) is str and value.strip():
                fields[key] = value
    if "description" not in fields:
        fields["description"] = _description(page)
    return BookInfo(identifier, name, url, tags=tags, **fields)


def book_hash(page: BeautifulSoup) -> str:
    for script in page.find_all("script"):
        for _, args in calls(script.string or "", "Kmoe.book"):
            if not args:
                continue
            # 旧单参数调用直接放标识；有回调时固定取第二个参数。
            field = args[0] if len(args) == 1 else args[1]
            if len(field) == 4 and field[:2] == ("getHash", "(") and field[-1] == ")":
                field = field[2:3]
            value = literal(field)
            if value is not None and value.strip():
                return value.strip()
    raise ResponseParseError("BOOK_HASH_MISSING", "书籍详情页缺少 Kmoe.book 卷标识。")


def parse_volumes(data) -> tuple[VolInfo, ...]:
    if not isinstance(data, dict):
        raise ResponseParseError("VOLUME_RESPONSE_INVALID", "卷响应的 JSON 顶层不是对象。")
    rows = data.get("voldata")
    if not isinstance(rows, list):
        raise ResponseParseError("VOLUME_LIST_INVALID", "卷响应缺少有效的 voldata 列表。")
    volumes = []
    incomplete = False
    for number, row in enumerate(rows, 1):
        prefix = f"第 {number} 条卷记录"
        if not isinstance(row, list) or len(row) < 12:
            raise ResponseParseError("VOLUME_ROW_INVALID", f"{prefix}不是列表或不足 12 个字段。")
        if not isinstance(row[0], str) or not row[0].strip():
            raise ResponseParseError("VOLUME_ID_INVALID", f"{prefix}的卷 ID（字段 0）无效。")
        if not isinstance(row[5], str) or not row[5].strip():
            raise ResponseParseError("VOLUME_NAME_INVALID", f"{prefix}的卷名（字段 5）无效。")
        try:
            vol_type = _VOLUME_TYPES[row[3]]
        except (KeyError, TypeError) as exc:
            raise ResponseParseError("VOLUME_TYPE_INVALID", f"{prefix}的卷类型（字段 3）无效。") from exc
        try:
            if isinstance(row[4], bool) or (isinstance(row[4], float) and not row[4].is_integer()):
                raise ValueError
            index = int(row[4])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ResponseParseError("VOLUME_INDEX_INVALID", f"{prefix}的卷索引（字段 4）无效。") from exc
        try:
            if isinstance(row[11], bool):
                raise ValueError
            size = float(row[11])
            if not math.isfinite(size) or size < 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError) as exc:
            raise ResponseParseError("VOLUME_SIZE_INVALID", f"{prefix}的卷大小（字段 11）无效。") from exc
        try:
            if isinstance(row[6], bool) or (isinstance(row[6], float) and not row[6].is_integer()):
                raise ValueError
            pages = int(row[6])
            if pages < 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            pages = 0
            incomplete = True
        extra = str(row[1])
        volumes.append(
            VolInfo(
                row[0],
                {"0": "无", "1": "最近一週更新", "2": "90天內曾下載/推送"}.get(extra, f"未知({extra})"),
                row[2] == "1",
                vol_type,
                index,
                row[5],
                pages,
                size,
            )
        )
    return IncompleteRows(volumes) if incomplete else tuple(volumes)
