"""虚构书页只提供本次详情与卷列表，不允许补资料时另取资源。"""

import asyncio

import pytest
from aiohttp import ClientSession, DummyCookieJar, web
from bs4 import BeautifulSoup

from examples.kmoe_offline import local_site
from kmdr.kmoe._pages import parse_book
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import ResponseParseError
from kmdr.kmoe.models import BookInfo

LINK = "./m/c/aZ90.htm?from=search#volumes"
PAGE = """
<a href="/other">站外作者</a><div>作者：无关</div>
<table><tr><td class="author">
<font class="text_bglight_big">示例</font>
<img id="logo_hd"><img id="logo_r18" style="display:none"><img id="logo_color2">
{metadata}
</td></tr></table>
<input name="bookid" value="pageID"><script>Kmoe.book("volumeHash");</script>
"""
METADATA = """
<br>作&nbsp;者：<a href="/one">甲</a><a></a><span style="DISPLAY: none !important"><a>隐藏</a></span>
<a hidden>隐藏</a><a aria-hidden="true">隐藏</a><a href="/two">乙 <b>二</b></a>、<a>丙</a>
維護者：<a>维护者</a> 掃圖：<a>扫图者</a><br>
<span>狀 態</span> : <b>連載中</b>　地區：<a>日本</a>　語言：繁體中文<br>
出版：2020　更新：<span style="visibility:hidden">2021-01-02</span>
"""


def _book(metadata="", known=None, *, extra=""):
    return parse_book(BeautifulSoup(PAGE.format(metadata=metadata) + extra, "html.parser"), LINK, known)


def _details(body, seen):
    async def run():
        async def respond(request):
            seen.append(request.raw_path)
            if request.path == "/c/aZ90.htm":
                return web.Response(text=body)
            if request.path == "/data_book.php":
                return web.json_response({"voldata": [["v1", "0", "0", "單行本", "1", "卷名", "2", "", "", "", "", "3"]]})
            raise AssertionError("不应访问其他资源")

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", respond)
        async with local_site(app) as origin, ClientSession(cookie_jar=DummyCookieJar()) as session:
            return await KmoeClient(session, origin).book_details(LINK)

    return asyncio.run(run())


def test_details_fill_visible_metadata_only_from_existing_requests():
    seen = []
    details = _details(PAGE.format(metadata=METADATA), seen)
    assert seen == ["/c/aZ90.htm", "/data_book.php?h=volumeHash"]
    assert details.book == BookInfo("pageID", "示例", LINK, "甲、乙 二、丙", "連載中", "", ("HD", "全彩"), "日本", "繁體中文")
    assert [v.id for v in details.volumes] == ["v1"]


def test_known_valid_metadata_wins_without_changing_the_original():
    known = BookInfo("catalogID", "旧书名", LINK, "原作者", "已完结", "昨日", ("原标签",), "原地区", "  ", "原简介")
    result = _book(METADATA + "<br>更新：2024-03-01", known)
    assert result == BookInfo("pageID", "示例", LINK, "原作者", "已完结", "昨日", ("HD", "全彩"), "原地区", "繁體中文", "原简介")
    assert known.id == "catalogID" and known.tags == ("原标签",) and known.language == "  "


@pytest.mark.parametrize("missing", ["", "作者：<a> </a> 维护：他人", "<span hidden>作者：甲</span>", "出版：2020 更新：2020-02-31"])
def test_missing_metadata_stays_empty_and_never_uses_the_publication_year(missing):
    assert _book(missing) == BookInfo("pageID", "示例", LINK, "", "", "", ("HD", "全彩"))


def test_plain_text_labels_can_appear_in_any_order():
    result = _book('语言：中文 地区：本地<br>状态：完结<br>作者：甲，乙<br>作者：<span class="hide">假名</span>丙<br>更新时间：2024-02-29')
    assert (result.author, result.status, result.region, result.language, result.last_update) == ("甲、乙、丙", "完结", "本地", "中文", "2024-02-29")


@pytest.mark.parametrize("label", ["維 護 者", "掃&nbsp;圖&nbsp;者", "维　护 者", "扫 图&nbsp;者"])
def test_spaced_credit_labels_end_the_author_field(label):
    assert _book(f"作者：<a>甲</a> {label}：<a>乙</a>").author == "甲"


@pytest.mark.parametrize(
    ("removed", "code"),
    [("text_bglight_big", "BOOK_NAME_MISSING"), ("pageID", "BOOK_ID_VALUE_INVALID"), ("volumeHash", "BOOK_HASH_MISSING")],
)
def test_complete_optional_metadata_cannot_replace_required_fields(removed, code):
    seen = []
    with pytest.raises(ResponseParseError) as error:
        _details(PAGE.format(metadata=METADATA).replace(removed, ""), seen)
    assert error.value.code == code and seen == ["/c/aZ90.htm"]


TARGET = 'document.getElementById("div_desc_content").innerHTML'
PROMPT = '<div id="div_desc_content">請先<a href="/login.php">登入</a>後查看簡介。</div>'


def test_visible_description_is_plain_text_and_precedes_scripts_without_fetching_resources():
    body = (
        PAGE.format(metadata=METADATA)
        + f"""
    <div id="div_desc_content">
        <p>第一段&amp;正文<br>第二行 <a href="https://untrusted.invalid/">文字</a></p>
        <style>body {{ display:none }}</style><script>fetch('/more')</script>
        <p><b>第三</b>段\x01<span hidden>隐藏内容</span><!--假正文--></p>
        <img src="/cover"><iframe src="/ad">广告</iframe>
    </div>
    <script>{TARGET} = "脚本内容";</script><script src="/external.js"></script>"""
    )
    seen = []
    details = _details(body, seen)
    assert details.book.description == "第一段&正文\n第二行 文字\n第三段"
    assert seen == ["/c/aZ90.htm", "/data_book.php?h=volumeHash"]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        (r'''"甲\n乙\u3002<br />丙&amp;丁"''', "甲\n乙。\n丙&丁"),
        (r""" '<p>It\'s \"fine\"</p><a href="/other">跳转<\/a>\x21' """, """It's "fine"\n跳转!"""),
        (r'''"\uD83C\uDF1F\u0001"''', "🌟"),
        (r'''"<style>隐藏</style><img src='/a'>文章<script>fetch('/b')<\/script>"''', "文章"),
    ],
)
def test_static_assignment_decodes_only_string_and_visible_html(expression, expected):
    script = f"/* {TARGET} = '伪装'; */\n{TARGET} /* 注释 */ = {expression};"
    assert _book(extra=f"{PROMPT}<script>{script}</script>").description == expected


@pytest.mark.parametrize(
    "script",
    [
        f"// {TARGET} = '注释';",
        f"/* {TARGET} = '伪装'; */",
        f"const example = '{TARGET} = 1;';",
        f"const example = `{TARGET} = '示例';`;",
        f"const pattern = /{TARGET} = '伪装';/;",
        f"other.{TARGET} = '其他对象';",
        f"if (flag) {{ {TARGET} = '条件赋值'; }}",
        f"{TARGET} = '前缀' + fetch('/extra');",
        f"{TARGET} = readDescription();",
        f"{TARGET} = `模板`;",
        f"{TARGET} = '截断;",
        f"{TARGET} = '甲'; {TARGET} = '乙';",
        f"{TARGET} = '甲'; {TARGET} += suffix;",
        f"{TARGET} = '登录后即可查看';",
        TARGET + r""" = "\ud800";""",
        TARGET + r""" = "\uZZZZ";""",
    ],
)
def test_unreliable_script_and_placeholder_never_become_description(script):
    book = _book(extra=f"{PROMPT}<script>{script}</script>")
    assert book.description == "" and book.id == "pageID"


def test_existing_description_wins_over_page_and_dynamic_fallback_never_blocks_volume_selection():
    known = BookInfo("catalogID", "示例", LINK, "", "", "", description="原文")
    assert _book(known=known, extra='<div id="div_desc_content">页面正文</div>').description == "原文"
    seen = []
    body = PAGE.format(metadata="") + PROMPT + f"<script>{TARGET} = fetch('/extra');</script>"
    details = _details(body, seen)
    assert details.book.description == "" and [volume.id for volume in details.volumes] == ["v1"]
    assert seen == ["/c/aZ90.htm", "/data_book.php?h=volumeHash"]


@pytest.mark.parametrize("text", ["少女登入遊戲的故事。", "少女登录后，看见一只猫。", "登录后，看见一只猫。"])
def test_description_about_login_is_not_necessarily_an_access_prompt(text):
    assert _book(extra=f'<div id="div_desc_content">{text}</div>').description == text


def test_login_prompt_does_not_displace_static_text():
    extra = f'<div id="div_desc_content">登入以查看簡介</div><script>{TARGET} = "真实正文";</script>'
    assert _book(extra=extra).description == "真实正文"


@pytest.mark.parametrize("fragment", ["<![BROKEN[bad]]>", "<!--bad", "有效<!--注释-->残缺<!--", "<span class="])
def test_malformed_optional_markup_never_blocks_volumes(fragment):
    seen = []
    body = PAGE.format(metadata="") + PROMPT + f'<script>{TARGET} = "{fragment}";</script>'
    details = _details(body, seen)
    assert details.book.description == "" and [volume.id for volume in details.volumes] == ["v1"]
    assert seen == ["/c/aZ90.htm", "/data_book.php?h=volumeHash"]


@pytest.mark.parametrize("prompt", ["請訪問原站", "请前往原站查看完整简介", "正在載入…", "暂无简介", "無權限查看"])
def test_access_or_loading_messages_are_not_descriptions(prompt):
    assert _book(extra=f'<div id="div_desc_content">{prompt}</div>').description == ""


@pytest.mark.parametrize(
    "wrapper", ['<script src="/external.js">{}</script>', '<script type="text/plain">{}</script>', "<template><script>{}</script></template>"]
)
def test_inert_or_external_script_is_not_a_source(wrapper):
    assert _book(extra=wrapper.format(f"{TARGET} = '伪装';")).description == ""
