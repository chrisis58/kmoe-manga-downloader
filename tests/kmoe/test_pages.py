"""离线复用旧解析样本形状，并经回环端点验证目录与详情组合。"""

import asyncio
import json

import pytest
from aiohttp import ClientSession, DummyCookieJar, web
from bs4 import BeautifulSoup

from examples.kmoe_offline import local_site
from kmdr.kmoe import _pages
from kmdr.kmoe._pages import book_hash, parse_book, parse_followed, parse_search, parse_volumes
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import ResponseParseError, SiteRejected
from kmdr.kmoe.models import BookInfo, IncompleteRows, VolInfo, VolumeType

# 使用本地保存页面的 .author 及标签图标结构，替换标题、ID、资源和卷标识；
# 补入 G1 旧降级测试中的 Kmoe.book、voldata 和关注列表形状，无真实会话或授权参数。
HASH = "1234567890abcdef"
BOOK = f'''
<table class="book_list"><tr><td class="author">
<font class="text_bglight_big">示例书籍</font>
<img id="logo_r15" style=""><img id="logo_r18" style="display:none">
<img id="logo_hd" style=""><img id="logo_rtl" style="width:56px;">
</td></tr></table>
<input type="hidden" name="bookid" value="aZ90">
<script>Kmoe.book(dispBook, "{HASH}", extra(")"));</script>
'''
ROW = ["vol-id", "0", "0", "單行本", "1", "第一卷", "20", "", "", "", "", "10"]
PAGER = 'disp_divpage("div_page", "示例", "4", "2");'
FOLLOW_HEADER = '<tr style="height:36px;"><td></td><td>書名</td></tr>'
FOLLOW_MISSING = '<tr style="height:36px;"><td>1</td><td>链接缺失</td></tr>'


def _search_row(url, target="container"):
    fields = (url, "", "", "", "hide", "hide", "hide", "10", "<b>示例</b>&amp;书", "作者", "更新中", "12 月")
    return f"disp_divinfo( {target}, {', '.join(json.dumps(value, ensure_ascii=False) for value in fields)} );"


@pytest.mark.parametrize(
    "link",
    [
        "/c/aZ90.htm",
        "https://mock.invalid/m/c/aZ90.htm?from=search",
        "/c/aZ90.htm#volumes",
        "https://mock.invalid:8443/c/aZ90.htm?from=search#volumes",
        "c/aZ90.htm",
        "./m/c/aZ90.htm",
        "//mock.invalid/c/aZ90.htm",
    ],
)
def test_protocol_keeps_original_book_link(link):
    catalog = parse_search(f"<script>{PAGER}{_search_row(link)}</script>", 2)
    assert type(catalog.books[0]) is BookInfo and catalog.books[0].url == link
    assert catalog.books[0].id == "aZ90"
    followed = parse_followed(f'{FOLLOW_HEADER}<tr style="height:36px;"><td>2</td><td><a href="{link}">示例</a></td></tr>')
    assert followed[0].url == link
    details = parse_book(BeautifulSoup(BOOK, "html.parser"), link, catalog.books[0])
    assert details.url == link and details.author == "作者" and details.status == "更新中 12 月"


@pytest.mark.parametrize("missing", [None, "作者", "更新", "状态", "坏行", "多个"])
def test_followed_marks_partial_rows_without_changing_books(missing):
    row = '<tr style="height:36px;"><td>1</td><td><a href="/c/b.htm">示例</a></td><td>作者</td><td>更新</td><td>状态</td></tr>'
    if missing in ("坏行", "多个"):
        row = FOLLOW_MISSING + row
    if missing is not None:
        row = row.replace("作者" if missing == "多个" else missing, " ")
    books = parse_followed(f"<table>{FOLLOW_HEADER}{row}</table>")
    assert isinstance(books, tuple) and isinstance(books, IncompleteRows) is (missing in ("坏行", "多个"))
    (book,) = books
    assert book.id == "b" and book.url == "/c/b.htm"
    assert bool(book.author and book.status and book.last_update) is (missing in (None, "坏行"))
    assert type(parse_followed(FOLLOW_HEADER)) is tuple


@pytest.mark.parametrize("value", [None, "未知", False, -1, 1.5])
def test_missing_page_count_is_distinct_from_real_zero(value):
    row = list(ROW)
    row[6] = value
    volumes = parse_volumes({"voldata": [ROW, row]})
    assert isinstance(volumes, IncompleteRows) and [volume.pages for volume in volumes] == [20, 0]
    row[6] = "0"
    clean = parse_volumes({"voldata": [ROW, row]})
    assert type(clean) is tuple and clean == volumes


def test_search_encodes_spaces_like_site_pagination_over_http():
    async def run():
        paths = []

        async def search(request):
            paths.append(request.raw_path)
            return web.Response(text=f"<script>{PAGER}</script>")

        app = web.Application()
        app.router.add_get("/l/{tail:.*}", search)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            client = KmoeClient(session, site)
            await client.search("Love Live! 番外201-400")
            await client.search("A+B C", 3)
        assert paths == [
            "/l/Love+Live%21+%E7%95%AA%E5%A4%96201-400,all,all,sortpoint,all,all,none/1.htm",
            "/l/A%2BB+C,all,all,sortpoint,all,all,none/3.htm",
        ]

    asyncio.run(run())


def test_search_follow_details_and_volume_order_over_http():
    async def run():
        seen = []
        original = "https://fixture.invalid/m/c/aZ90.htm?from=search#volumes"

        async def search(request):
            seen.append((request.raw_path, request.cookies.get("fixture")))
            return web.Response(text=f"<script>{PAGER}{_search_row(original)}</script>")

        async def followed(request):
            seen.append((request.path, request.cookies.get("fixture")))
            return web.Response(text=f'{FOLLOW_HEADER}{FOLLOW_MISSING}<tr style="height:36px;"><td>2</td><td><a href="{original}">示例</a></td></tr>')

        async def details(request):
            identity = request.cookies.get("fixture")
            seen.append((request.raw_path, identity))
            if not identity:
                return web.Response(text=BOOK.replace("示例书籍", "為符合要求，此書內容已屏蔽"))
            reply = web.Response(text=BOOK)
            reply.set_cookie("fixture", "must-not-override")
            return reply

        async def volumes(request):
            seen.append((request.path, request.cookies.get("fixture"), request.query["h"]))
            extra = ["extra", "1", "1", "番外篇", "1", "附录", None, "", "", "", "", "9.5"]
            serial = ["serial", "2", "0", "話", "15", "第十五话", "11", "", "", "", "", "12"]
            # 和旧站一样，不依赖 JSON Content-Type。
            return web.Response(text=json.dumps({"voldata": [ROW, serial, extra]}))

        app = web.Application()
        app.router.add_get("/l/{tail:.*}", search)
        app.router.add_get("/myfollow.php", followed)
        app.router.add_get("/c/aZ90.htm", details)
        app.router.add_get("/data_book.php", volumes)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            client = KmoeClient(session, site)
            cookies = {"fixture": "account-b"}
            results = await client.search("中文/,", 2)
            assert (results.page, results.total_pages) == (2, 4)
            assert (results.books[0].name, results.books[0].tags) == ("示例&书", ("日語",))
            books = await client.followed(cookies=cookies)
            assert books[0].url == original and isinstance(books, IncompleteRows)
            with pytest.raises(SiteRejected) as restricted:
                await client.book_details(original)
            assert restricted.value.code == "BOOK_RESTRICTED"
            result = await client.book_details(original, known_book=results.books[0], cookies=cookies)
            assert result.book.url == original and result.book.author == "作者" and result.book.last_update == "12 月"
            assert result.book.tags == ("R15", "HD", "點左翻頁")
            assert result.volumes[0] == VolInfo("vol-id", "无", False, VolumeType.VOLUME, 1, "第一卷", 20, 10)
            assert [volume.vol_type for volume in result.volumes] == [VolumeType.VOLUME, VolumeType.SERIALIZED, VolumeType.EXTRA]
            assert result.volumes[1].index == 15 and result.volumes[-1].pages == 0 and result.volumes[-1].is_last
            assert isinstance(result.volumes, IncompleteRows)
            assert seen == [
                ("/l/%E4%B8%AD%E6%96%87%2F%2C,all,all,sortpoint,all,all,none/2.htm", None),
                ("/myfollow.php", "account-b"),
                ("/c/aZ90.htm", None),
                ("/c/aZ90.htm", "account-b"),
                ("/data_book.php", "account-b", HASH),
            ]
            assert not session.closed

    asyncio.run(run())


def test_empty_pages_and_unrecognized_responses_over_http():
    async def run():
        seen = []

        async def handler(request):
            seen.append((request.raw_path, request.cookies.get("fixture"), request.query.get("h")))
            path = request.path
            if path.startswith("/l/"):
                if path.endswith("/5.htm"):
                    return web.Response(text=f"<script>{PAGER}</script>")
                return web.Response(text="<html>无法识别的响应</html>")
            if path == "/myfollow.php":
                return web.Response(text=f"<table>{FOLLOW_HEADER}</table>")
            if path == "/c/aZ90.htm":
                # G1 短标识写法；查询时仅发送路径，不转发未知后缀。
                response = web.Response(text=BOOK.replace(f'Kmoe.book(dispBook, "{HASH}", extra(")"))', 'Kmoe.book("hash")'))
                response.set_cookie("fixture", "book-visit")
                return response
            if request.cookies.get("fixture") == "broken-json":
                return web.Response(text="<html>不是卷数据</html>")
            return web.json_response({"voldata": []})

        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            client = KmoeClient(session, site)
            page = await client.search("示例", 5)
            assert (page.books, page.page, page.total_pages) == ((), 5, 4)
            with pytest.raises(ResponseParseError, match="搜索结果"):
                await client.search("示例", 6)
            assert await client.followed(cookies={"fixture": "account-a"}) == ()
            raw_link = "./m/c/aZ90.htm?unknown=fixture-token#private"
            result = await client.book_details(raw_link)
            assert result.volumes == () and result.book.url == raw_link
            assert seen[-2:] == [("/c/aZ90.htm", None, None), ("/data_book.php?h=hash", "book-visit", "hash")]
            with pytest.raises(ResponseParseError) as invalid:
                await client.book_details(raw_link, cookies={"fixture": "broken-json"})
            assert invalid.value.code == "VOLUME_JSON_INVALID"

    asyncio.run(run())


def test_detail_snapshots_explicit_cookies_and_keeps_visit_cookies_local():
    async def run():
        a_started, release_a = asyncio.Event(), asyncio.Event()
        requests = []
        visits = iter(("visit-first", "visit-ignored", "visit-last"))

        async def book(request):
            identity = request.cookies.get("fixture")
            requests.append((request.path, identity))
            if identity == "a":
                a_started.set()
                await release_a.wait()
            response = web.Response(text=BOOK)
            response.set_cookie("fixture", "server-update" if identity is not None else next(visits))
            return response

        async def volumes(request):
            requests.append((request.path, request.cookies.get("fixture")))
            return web.json_response({"voldata": []})

        app = web.Application()
        app.router.add_get("/c/aZ90.htm", book)
        app.router.add_get("/data_book.php", volumes)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            client = KmoeClient(session, site)
            link = "/c/aZ90.htm"
            supplied = {"fixture": "a"}
            pending = asyncio.create_task(client.book_details(link, cookies=supplied))
            try:
                await asyncio.wait_for(a_started.wait(), 2)
                supplied["fixture"] = "b"
            finally:
                release_a.set()
                await asyncio.wait_for(pending, 2)
            await client.book_details(link, cookies=supplied)
            await client.book_details(link, cookies=None)
            await client.book_details(link, cookies={})
            await client.book_details(link, cookies=None)
            assert requests == [
                (link, "a"),
                ("/data_book.php", "a"),
                (link, "b"),
                ("/data_book.php", "b"),
                (link, None),
                ("/data_book.php", "visit-first"),
                (link, None),
                ("/data_book.php", None),
                (link, None),
                ("/data_book.php", "visit-last"),
            ]
            assert supplied == {"fixture": "b"} and not session.closed

    asyncio.run(run())


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (BOOK.replace("text_bglight_big", "changed"), "BOOK_NAME_MISSING"),
        (BOOK.replace('name="bookid"', ""), "BOOK_ID_INPUT_MISSING"),
        (BOOK.replace('value="aZ90"', 'value=""'), "BOOK_ID_VALUE_INVALID"),
        (BOOK.split("<script>")[0], "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script>Kmoe.book(dispBook, "", extra(")"));</script>', "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script>/* Kmoe.book("fake") */\n// Kmoe.book("other")\n</script>', "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + "<script>const text = 'Kmoe.book(\"decoy\")';</script>", "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script>Kmoe.book(dispBook, helper("not-a-hash"));</script>', "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script>Kmoe.book(dispBook, "hash", other({key: ")"})</script>', "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script>Kmoe.book(dispBook, "", other(Kmoe.book("nested"))</script>', "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script><!-- Kmoe.book("old"); --></script>', "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script>const p=/Kmoe.book("sample")/;</script>', "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script>const p=/Kmoe.book("truncated");</script>', "BOOK_HASH_MISSING"),
        (BOOK.split("<script>")[0] + '<script>other.Kmoe.book("remote");</script>', "BOOK_HASH_MISSING"),
    ],
)
def test_detail_invalid_fields_never_request_volume_data(body, code):
    async def run():
        requests = []

        async def handler(request):
            requests.append(request.path)
            return web.Response(text=body)

        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            with pytest.raises(ResponseParseError) as failure:
                await KmoeClient(session, site).book_details("/c/aZ90.htm")
            assert failure.value.code == code and requests == ["/c/aZ90.htm"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "call",
    [
        'Kmoe.book("hash")',
        'Kmoe.book( dispBook, "hash" );',
        "Kmoe.book(dispBook, 'hash')",
        'Kmoe.book(dispBook, getHash("hash"))',
        'Kmoe.book(dispBook, "hash", extra(")", "0123456789abcdef"))',
        '// Kmoe.book("ignore-line")\n/* Kmoe.book("ignore-block") */ Kmoe.book(dispBook, /* between */ getHash("hash"));',
    ],
)
def test_book_hash_reads_only_the_designated_parameter(call):
    assert book_hash(BeautifulSoup(f"<script>{call}</script>", "html.parser")) == "hash"


@pytest.mark.parametrize("scope", ["", "window.", "globalThis."])
@pytest.mark.parametrize(
    "decoy",
    [
        '<!-- Kmoe.book("old"); -->',
        r'const p = /Kmoe.book("sample")[/)]\//gi;',
        'if (fixture) /Kmoe.book("sample")/.test(other);',
        'const n = 84 / 7 / 2;\n  --> Kmoe.book("old-close");',
    ],
)
def test_following_real_book_call_is_not_hidden_by_non_call_text(scope, decoy):
    async def run():
        requested = []

        async def page(request):
            requested.append(request.path)
            body = BOOK.split("<script>")[0] + f'<script>{decoy}\n{scope}Kmoe.book(dispBook, "real");</script>'
            return web.Response(text=body)

        async def volumes(request):
            requested.append((request.path, request.query.get("h")))
            return web.json_response({"voldata": []})

        app = web.Application()
        app.router.add_get("/c/aZ90.htm", page)
        app.router.add_get("/data_book.php", volumes)
        async with local_site(app) as site, ClientSession(cookie_jar=DummyCookieJar()) as session:
            assert (await KmoeClient(session, site).book_details("/c/aZ90.htm")).volumes == ()
        assert requested == ["/c/aZ90.htm", ("/data_book.php", "real")]

    asyncio.run(run())


def test_search_requires_complete_calls_and_accepts_nested_row_target():
    row = _search_row("/c/aZ90.htm", 'document.getElementById("r1")')
    nested = _search_row("/c/aZ91.htm", 'document.getElementById(select(["r1", "r2"][0], {close: ")"}))')
    empty = parse_search(f"<script>{PAGER}</script>", 5)
    assert (empty.books, empty.page, empty.total_pages) == ((), 5, 4)
    page = parse_search(f"<script>{PAGER}{row}{nested}</script>", 2)
    assert ([book.id for book in page.books], page.total_pages) == (["aZ90", "aZ91"], 4)
    assert parse_search(f"<script>// {row}\n{PAGER}</script>", 2).books == ()


@pytest.mark.parametrize("scope", ["window.", "globalThis."])
def test_search_accepts_explicit_global_rows_and_pagers(scope):
    row = _search_row("/c/aZ90.htm")
    fake_row = _search_row("/c/wrong.htm")
    for pager in (PAGER, f"{scope}{PAGER}"):
        content = f"<script>{pager}</script><ScRiPt data-note='>'>{scope}{row}other.window.{fake_row}other.{fake_row}</sCrIpT>"
        result = parse_search(content, 2)
        assert result.total_pages == 4 and [book.id for book in result.books] == ["aZ90"]
    empty = parse_search(f"<script>{scope}{PAGER}</script><!-- <script>{row}</script> -->", 5)
    assert empty.total_pages == 4 and empty.books == ()


@pytest.mark.parametrize("with_row", [False, True], ids=["empty-prefix", "row-prefix"])
@pytest.mark.parametrize("end", ["closed", "open-native", "open-dropped"], ids=str)
def test_search_rejects_truncated_later_script_independently_of_html_parser(monkeypatch, with_row, end):
    row = _search_row("/c/aZ90.htm")
    prefix = f"<script>{PAGER}</script>" + (f"<script>{row}</script>" if with_row else "")
    next_script = '<script>disp_divinfo(el,"/c/aZ91.htm"'
    content = prefix + next_script + ("</script>" if end == "closed" else "")
    if end == "open-dropped":
        # 复现另一 html.parser 版本静默丢弃最后一个未闭合 script 的输出。
        def drop_unclosed(raw, *args, **kwargs):
            return BeautifulSoup(prefix if raw == content else raw, *args, **kwargs)

        monkeypatch.setattr(_pages, "BeautifulSoup", drop_unclosed)
    with pytest.raises(ResponseParseError) as failure:
        parse_search(content, 2)
    assert failure.value.code == "SEARCH_RESPONSE_INVALID"
    complete = parse_search(prefix + f"<script>{_search_row('/c/aZ91.htm')}</script>", 2)
    assert complete.total_pages == 4 and [book.id for book in complete.books] == (["aZ90", "aZ91"] if with_row else ["aZ91"])
    assert [book.id for book in parse_search(prefix, 2).books] == (["aZ90"] if with_row else [])


@pytest.mark.parametrize(
    "script",
    [
        'disp_divpage("div_page", "term", "4"',
        PAGER + _search_row("/c/aZ90.htm", 'document.getElementById("r1")').rstrip(");"),
        _search_row("/c/aZ90.htm") + 'disp_divpage("div_page", "term", "4"',
        'disp_divpage("div_page", "term", "4", ); disp_divinfo()',
        PAGER + _search_row("/c/aZ90.htm", "f(" * 40 + "row" + ")" * 40),
        PAGER + _search_row("/c/aZ90.htm").replace(', "12 月"', ""),
    ],
)
def test_search_rejects_truncated_pager_or_row(script):
    with pytest.raises(ResponseParseError) as failure:
        parse_search(f"<script>{script}</script>", 2)
    assert failure.value.code == "SEARCH_RESPONSE_INVALID"


@pytest.mark.parametrize(
    "link",
    [
        "https://mock.invalid:/c/aZ90.htm",
        "//mock.invalid:0/c/aZ90.htm",
        "/./c/aZ90.htm",
        "https://a..b/c/aZ90.htm",
        "https://999.1.2.3/c/aZ90.htm",
        "//-host.invalid/c/aZ90.htm",
    ],
)
def test_followed_skips_malformed_links_without_rewriting_valid_protocol_links(link):
    bad = f'<tr style="height:36px;"><td>1</td><td><a href="{link}">坏地址</a></td></tr>'
    good_link = "https://mock.invalid:443/m/c/aZ90.htm?unknown=fixture-token#private"
    good = f'<tr style="height:36px;"><td>2</td><td><a href="{good_link}">好地址</a></td></tr>'
    assert [book.url for book in parse_followed(f"<table>{FOLLOW_HEADER}{bad}{good}</table>")] == [good_link]
    with pytest.raises(ResponseParseError) as failure:
        parse_followed(f"<table>{FOLLOW_HEADER}{bad}</table>")
    assert failure.value.code == "FOLLOW_BOOKS_UNRESOLVABLE"


@pytest.mark.parametrize(
    ("value", "code"),
    [([], "VOLUME_RESPONSE_INVALID"), ({}, "VOLUME_LIST_INVALID"), ({"voldata": [["id"]]}, "VOLUME_ROW_INVALID")],
)
def test_invalid_volume_structure(value, code):
    with pytest.raises(ResponseParseError) as failure:
        parse_volumes(value)
    assert failure.value.code == code


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        (0, "", "VOLUME_ID_INVALID"),
        (3, "", "VOLUME_TYPE_INVALID"),
        (4, "bad", "VOLUME_INDEX_INVALID"),
        (4, True, "VOLUME_INDEX_INVALID"),
        (4, 1.5, "VOLUME_INDEX_INVALID"),
        (4, "1.5", "VOLUME_INDEX_INVALID"),
        (5, "", "VOLUME_NAME_INVALID"),
        (11, "NaN", "VOLUME_SIZE_INVALID"),
        (11, False, "VOLUME_SIZE_INVALID"),
    ],
)
def test_invalid_row_does_not_return_partial_volume_list(field, value, code):
    broken = list(ROW)
    broken[field] = value
    with pytest.raises(ResponseParseError) as failure:
        parse_volumes({"voldata": [ROW, broken]})
    assert failure.value.code == code


def test_parser_does_not_treat_damaged_content_as_empty():
    with pytest.raises(ResponseParseError, match="搜索结果"):
        parse_search(f'<script>{PAGER}disp_divinfo(div, "truncated"</script>', 2)
    with pytest.raises(ResponseParseError) as failure:
        parse_followed(f"<table>{FOLLOW_HEADER}{FOLLOW_MISSING}</table>")
    assert failure.value.code == "FOLLOW_BOOKS_UNRESOLVABLE"
    with pytest.raises(ResponseParseError) as failure:
        parse_followed("<html>坏页面</html>")
    assert failure.value.code == "FOLLOW_ROWS_MISSING"
    assert book_hash(BeautifulSoup(BOOK, "html.parser")) == HASH
