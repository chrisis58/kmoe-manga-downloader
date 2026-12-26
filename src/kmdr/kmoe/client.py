"""借用 aiohttp 会话的独立 Kmoe 客户端。"""

import asyncio
import inspect
import re
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import quote, quote_plus

from aiohttp import ClientError, ClientOSError, ClientResponse, ClientResponseError, ClientSession, ClientTimeout, ServerDisconnectedError
from bs4 import BeautifulSoup
from yarl import URL

from ._account import AccountProfile, parse_account
from ._pages import BookDetails, SearchPage, book_hash, book_id, parse_book, parse_followed, parse_search, parse_volumes
from ._sources import DownloadSource
from ._urls import http_origin, split_url
from .errors import CommunicationError, ResponseParseError, SiteRejected
from .models import BookInfo

_LOGIN = "/login.php"
_DOWNLOAD_FORMAT = {"epub": 2, "mobi": 1}
_LOGIN_MESSAGES = {
    "e400": "账号或密码错误。",
    "e401": "站点拒绝了登录请求。",
    "e402": "账号已注销。",
    "e403": "登录验证已失效。",
}


def _has_invalid_url_characters(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ch in "\\\x7f" for ch in value)


def _origin(value: str) -> URL:
    if _has_invalid_url_characters(value):
        raise ValueError("站点地址含无效字符")
    url = URL(value)
    if url.scheme not in ("http", "https") or not url.host or url.raw_user is not None or url.raw_password is not None:
        raise ValueError("站点地址必须是未嵌入凭证的 HTTP(S) 地址")
    return url.origin()


def _is_login_redirect(url: URL, location: str) -> bool:
    try:
        target = split_url(location)
        if target.scheme or location.startswith("//"):
            origin = http_origin(split_url(str(url)))
            if http_origin(target, default_scheme=origin[0]) != origin:
                return False
        return url.join(URL(location)).path == _LOGIN
    except ValueError:
        return False


def _cookies(response: ClientResponse) -> dict[str, str]:
    return {key: morsel.value for key, morsel in response.cookies.items()}


async def _json(response: ClientResponse, code: str, message: str):
    try:
        return await response.json(content_type=None)
    except (ValueError, LookupError) as exc:
        raise ResponseParseError(code, message) from exc


async def _text(response: ClientResponse, code: str) -> str:
    try:
        return await response.text()
    except (UnicodeError, LookupError) as exc:
        raise ResponseParseError(code, "无法解码站点页面。") from exc


async def _do_not_replay(request, send):
    # aiohttp 会对部分无响应的 GET 隐式重新发包。Refer GET 可能已经在站点计费，不能重放。
    try:
        return await send(request)
    except (ClientOSError, ServerDisconnectedError) as exc:
        raise CommunicationError("Refer 取源时连接失败。") from exc


def _format_number(book_format: str) -> int:
    try:
        return _DOWNLOAD_FORMAT[book_format.lower()]
    except (AttributeError, KeyError):
        raise ValueError("书籍格式须为 epub 或 mobi") from None


def _segment(value: str) -> str:
    if not value.strip() or value in (".", "..") or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("书籍或卷标识无效")
    return quote(value, safe="")


class KmoeClient:
    """站点固定，认证按调用传入；不进入或关闭调用方的会话。

    如需隔离账号、镜像或匿名详情的访问 Cookie，调用方必须使用 DummyCookieJar，且不配置
    默认 Cookie 或认证头。客户端不修改外部会话；有状态 CookieJar 仍按 aiohttp 自身规则运行。
    代理、连接池、超时和 User-Agent 由会话所有者管理。
    """

    def __init__(
        self,
        session: ClientSession,
        base_url: str,
        *,
        before_credentials: Optional[Callable[[str], None]] = None,
        before_request: Optional[Callable[[str], None]] = None,
    ):
        """可选同步检查分别在站点请求和交付登录表单或显式凭证前接收实际来源，抛错即停止。

        before_request 还会在 aiohttp 每次尝试时复核，应可重复调用；启用后请求级中间件替代会话级中间件。
        """
        self._session = session
        self._base = _origin(base_url)
        self._before_credentials = before_credentials
        self._before_request = before_request
        if URL(base_url).raw_path != "/" or "?" in base_url or "#" in base_url:
            raise ValueError("基础地址只应包含站点来源")

    async def _check_attempt(self, request, send):
        # 复用连接中断时，aiohttp 可能在同一次 session.request 内再次发出 GET 或 HEAD。
        self._before_request(str(request.url.origin()))
        return await send(request)

    @asynccontextmanager
    async def _response(self, method: str, url: URL, *, login_redirect: bool = False, guest: bool = False, **kwargs):
        if self._before_request is not None:
            self._before_request(str(url.origin()))
            kwargs["middlewares"] = (self._check_attempt, *kwargs.get("middlewares", ()))
        if self._before_credentials and not guest and (kwargs.get("cookies") or kwargs.get("data")):
            self._before_credentials(str(url.origin()))
        # 不自动携带本次认证信息去往重定向地址，也不让会话的默认状态检查抢先处理。
        try:
            async with self._session.request(method, url, allow_redirects=False, raise_for_status=False, **kwargs) as response:
                if login_redirect and response.status in (301, 302, 303, 307, 308):
                    if _is_login_redirect(url, response.headers.get("Location", "")):
                        raise SiteRejected("COOKIE_EXPIRED", "站点要求重新登录。")
                if not 200 <= response.status < 300:
                    raise CommunicationError(f"站点请求返回 HTTP {response.status}。", status=response.status)
                yield response
        except (ClientError, asyncio.TimeoutError) as exc:
            # CONNECT 代理拒绝也可能以 ClientResponseError 抛出，而不是交回 response。
            status = exc.status if isinstance(exc, ClientResponseError) else None
            if type(status) is not int or not 100 <= status <= 599:
                status = None
            raise CommunicationError("与站点通信失败。", status=status) from exc

    async def probe_mirror(self, *fallbacks: str, book_url: Optional[str] = None, timeout: float = 2.0) -> str:
        """依次探测书链来源、当前站点及给定备用站；仅接受登录入口 HTTP 200。"""
        if book_url and book_url.startswith("//"):
            book_url = f"{self._base.scheme}:{book_url}"
        primary = (_origin(book_url),) if book_url and URL(book_url).is_absolute() else ()
        candidates = dict.fromkeys((*primary, self._base, *(_origin(value) for value in fallbacks)))
        last_error = None
        for origin in candidates:
            try:
                async with self._response("HEAD", origin.with_path(_LOGIN), timeout=ClientTimeout(total=timeout)) as response:
                    if response.status == 200:
                        return str(origin)
            except CommunicationError as exc:
                last_error = exc
        raise CommunicationError("所有候选镜像均不可用。") from last_error

    async def login(self, username: str, password: str) -> dict[str, str]:
        """登录并返回新 Cookie，不改变客户端身份或保存凭证。"""
        async with self._response(
            "POST",
            self._base.with_path("/login_act.php"),
            data={"email": username, "passwd": password, "keepalive": "on"},
            headers={"Referer": _LOGIN},
        ) as response:
            result = await _json(response, "LOGIN_JSON_INVALID", "登录响应不是有效 JSON。")
            code = result.get("msgid") if isinstance(result, dict) else None
            if code != "m100":
                if isinstance(code, str) and re.fullmatch(r"e[0-9]{3}", code):
                    raise SiteRejected(code, _LOGIN_MESSAGES.get(code, "站点拒绝登录。"))
                raise ResponseParseError("LOGIN_CODE_INVALID", "无法识别登录响应标识。")
            cookies = _cookies(response)
            if not cookies:
                raise ResponseParseError("LOGIN_COOKIES_MISSING", "登录响应没有返回凭证。")
            return cookies

    async def search(self, keyword: str, page: int = 1, *, cookies: Optional[Mapping[str, str]] = None) -> SearchPage:
        """查询指定页；能识别的空页正常返回，不代换成默认搜索页。"""
        if type(page) is not int or page < 1:
            raise ValueError("搜索页码须为正整数")
        # 站点分页路径沿用表单编码：空格用 +，字面加号用 %2B；%20 可能被拒绝。
        route = f"/l/{quote_plus(keyword, safe='')},all,all,sortpoint,all,all,none/{page}.htm"
        async with self._response("GET", URL(f"{self._base}{route}", encoded=True), cookies=cookies, login_redirect=True) as response:
            return parse_search(await _text(response, "SEARCH_TEXT_INVALID"), page)

    async def followed(self, *, cookies: Mapping[str, str]) -> tuple[BookInfo, ...]:
        """读取关注书目。跳过损坏条目时返回 models.IncompleteRows 元组，缺失的附加资料保留为空。"""
        async with self._response("GET", self._base.with_path("/myfollow.php"), cookies=cookies, login_redirect=True) as response:
            return parse_followed(await _text(response, "FOLLOW_TEXT_INVALID"))

    async def book_details(self, url: str, *, known_book: Optional[BookInfo] = None, cookies: Optional[Mapping[str, str]] = None) -> BookDetails:
        """在本镜像请求桌面路径，保留原链接及已有资料。

        原链接是站点协议数据，不是可公开地址的保证。内容被屏蔽时，调用方可用本次认证显式重试。
        显式 Cookie（含空映射）在请求前复制并用于两跳；仅 None 允许使用本次书页发放的 Cookie。
        页数解析失败时以零代替，volumes 元组标为 models.IncompleteRows。
        """
        route = f"/c/{book_id(url)}.htm"
        sent = None if cookies is None else dict(cookies)
        async with self._response("GET", self._base.with_path(route), cookies=sent, login_redirect=True) as response:
            page = BeautifulSoup(await _text(response, "BOOK_TEXT_INVALID"), "html.parser")
            book = parse_book(page, url, known_book)
            identifier = book_hash(page)
            effective_cookies = _cookies(response) if sent is None else sent

        async with self._response(
            "GET", self._base.with_path("/data_book.php").with_query(h=identifier), cookies=effective_cookies, login_redirect=True, guest=sent is None
        ) as response:
            data = await _json(response, "VOLUME_JSON_INVALID", "卷响应不是有效 JSON。")
            return BookDetails(book, parse_volumes(data))

    async def account(self, *, cookies: Mapping[str, str]) -> AccountProfile:
        """在线查询指定 Cookie 的账号资料并返回更新后的 Cookie。"""
        sent = dict(cookies)
        async with self._response("GET", self._base.with_path("/my.php"), cookies=sent, login_redirect=True) as response:
            return parse_account(await _text(response, "PROFILE_TEXT_INVALID"), {**sent, **_cookies(response)})

    async def refer_source(
        self,
        book: str,
        volume: str,
        *,
        cookies: Mapping[str, str],
        book_format: str = "epub",
        vip: bool = False,
        on_response: Optional[Callable[[], None]] = None,
    ) -> DownloadSource:
        """获取 Refer 来源。状态成功后立即同步通知一次，再读取正文。

        业务拒绝、解析失败或正文读取中断不撤回已经发出的通知。不重放取源请求；
        该请求用防重放中间件替代 aiohttp 会话级中间件，不修改会话。
        调用方须直接通过会话连接参数、默认请求头或本方法的 Cookie 提供 Refer 所需信息，
        不可依赖会话级中间件为 Refer 注入必须的请求数据；未启用 before_request 时其他请求仍使用原中间件。
        """
        if on_response is not None and (inspect.iscoroutinefunction(on_response) or inspect.iscoroutinefunction(on_response.__call__)):
            raise TypeError("Refer 响应通知必须是同步函数")
        url = self._base.with_path("/getdownurl.php").with_query(b=book, v=volume, mobi=_format_number(book_format), vip=int(vip), json=1)
        async with self._response(
            "GET",
            url,
            cookies=dict(cookies),
            login_redirect=True,
            middlewares=(_do_not_replay,),
        ) as response:
            if on_response is not None:
                on_response()
            result = await _json(response, "REFER_JSON_INVALID", "Refer 响应不是有效 JSON。")

        code = result.get("code") if isinstance(result, dict) else None
        if type(code) is not int:
            raise ResponseParseError("REFER_CODE_INVALID", "Refer 响应缺少有效的状态代码。")
        if code != 200:
            message = result.get("msg")
            if isinstance(message, str) and "達到下載額度限制" in message:
                raise SiteRejected("QUOTA_EXCEEDED", "站点报告已达到下载额度限制。", site_code=code)
            raise SiteRejected("REFER_REJECTED", "站点拒绝提供下载来源。", site_code=code)
        link = result.get("url")
        if isinstance(link, str) and link and not _has_invalid_url_characters(link):
            try:
                supplied = URL(link, encoded=True)
                source = supplied if supplied.scheme else self._base.join(supplied)
                _origin(str(source))
            except ValueError:
                pass
            else:
                return DownloadSource(link if supplied.scheme else str(source), {"X-Km-From": "kb_http_down"})
        raise ResponseParseError("REFER_URL_INVALID", "Refer 响应缺少有效的下载链接。")

    def direct_source(
        self,
        book: str,
        volume: str,
        *,
        cookies: Mapping[str, str],
        book_format: str = "epub",
        vip: bool = False,
    ) -> DownloadSource:
        """只构造 Direct 来源；首次文件响应的状态确认归传输层。"""
        route = f"/dl/{_segment(book)}/{_segment(volume)}/1/{_format_number(book_format)}/{int(vip)}/"
        return DownloadSource(f"{self._base}{route}", cookies=cookies)
