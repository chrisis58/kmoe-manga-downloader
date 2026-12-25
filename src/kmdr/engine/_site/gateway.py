"""引擎内部的站点访问边界；只重试指定增强查询，不拥有会话或刷新账号。"""

from asyncio import Semaphore, sleep
from collections.abc import Awaitable, Callable, Iterator, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Optional, Protocol, TypeVar, Union

from kmdr.kmoe.errors import CommunicationError, ResponseParseError, SiteRejected

from ..errors import BusinessError

if TYPE_CHECKING:
    from kmdr.kmoe.client import AccountProfile, DownloadSource, KmoeClient, SearchPage
    from kmdr.kmoe.client import BookDetails as ProtocolBookDetails
    from kmdr.kmoe.models import BookInfo

_T = TypeVar("_T")
_REJECTIONS = {"COOKIE_EXPIRED": 21, "QUOTA_EXCEEDED": 22, "BOOK_RESTRICTED": 44}
_MAPPED = (CommunicationError, ResponseParseError, SiteRejected)
_TRANSIENT_HTTP = frozenset({408, 429, 500, 502, 503, 504})
_QUERY_BACKOFF = (1.0, 2.0)


class _TransientCommunicationError(BusinessError):
    """供引擎内部识别暂时通信失败；公开摘要仍是普通的 51。"""

    def __init__(self) -> None:
        super().__init__(51)


class CredentialSnapshot(Protocol):
    """账号存储提供本次身份的不可变快照；网关只读取 Cookie。"""

    @property
    def cookies(self) -> Mapping[str, str]: ...


def _cookies(credential: CredentialSnapshot) -> Mapping[str, str]:
    # 等候请求名额前取副本；显式空映射不等于匿名 None。
    return MappingProxyType(dict(credential.cookies))


def _is_transient(error: BaseException) -> bool:
    return isinstance(error, CommunicationError) and (error.status is None or error.status in _TRANSIENT_HTTP)


def _business_error(
    error: Union[CommunicationError, ResponseParseError, SiteRejected], *, login: bool = False, mirror: bool = False
) -> BusinessError:
    if isinstance(error, CommunicationError):
        if mirror:
            return BusinessError(11)
        return _TransientCommunicationError() if _is_transient(error) else BusinessError(51)
    if isinstance(error, ResponseParseError):
        return BusinessError(21) if login else BusinessError(53, diagnostic=error.code)
    code = error.code
    rejection = _REJECTIONS.get(code, 51) if type(code) is str else 51
    return BusinessError(21 if login else rejection)


def query_retry_budget() -> Iterator[float]:
    """为一个操作创建独立的退避额度；只在遇到可重试失败时向前推进。"""
    return iter(_QUERY_BACKOFF)


async def _checked(
    call: Callable[..., Awaitable[_T]], /, *args, login: bool = False, mirror: bool = False, retry_budget: Optional[Iterator[float]] = None, **kwargs
) -> _T:
    while True:
        try:
            return await call(*args, **kwargs)
        except _MAPPED as exc:
            delay = next(retry_budget, None) if retry_budget is not None and _is_transient(exc) else None
            if delay is None:
                error = _business_error(exc, login=login, mirror=mirror)
                break
        # 此时协议响应已退出，请求名额已归还。取消退避会直接停止下一次调用。
        await sleep(delay)
    # 不在异常处理器或上下文的 __exit__ 中抛出，否则 __context__ 仍保留原异常。
    raise error from None


class _Passthrough:
    """协议原样访问面；任务预算以外部注入的请求名额为准。"""

    __slots__ = ("_client", "_request_slots")

    def __init__(self, client: "KmoeClient", request_slots: Semaphore):
        self._client = client
        self._request_slots = request_slots

    async def _request(self, call: Callable[..., Awaitable[_T]], /, *args, **kwargs) -> _T:
        async with self._request_slots:
            return await call(*args, **kwargs)

    # 不自行补协议缺省值，也不拷贝直接传入的参数或结果。
    async def probe_mirror(self, *args, **kwargs) -> str:
        return await self._request(self._client.probe_mirror, *args, **kwargs)

    async def login(self, *args, **kwargs) -> dict[str, str]:
        return await self._request(self._client.login, *args, **kwargs)

    async def search(self, *args, **kwargs) -> "SearchPage":
        return await self._request(self._client.search, *args, **kwargs)

    async def followed(self, *args, **kwargs) -> tuple["BookInfo", ...]:
        return await self._request(self._client.followed, *args, **kwargs)

    async def book_details(self, *args, **kwargs) -> "ProtocolBookDetails":
        return await self._request(self._client.book_details, *args, **kwargs)

    async def account(self, *args, **kwargs) -> "AccountProfile":
        return await self._request(self._client.account, *args, **kwargs)

    async def refer_source(self, *args, **kwargs) -> "DownloadSource":
        return await self._request(self._client.refer_source, *args, **kwargs)

    def direct_source(self, *args, **kwargs) -> "DownloadSource":
        # Direct 在此只构造来源，实际文件请求由传输层取得名额。
        return self._client.direct_source(*args, **kwargs)


class KmoeGateway(_Passthrough):
    """绑定已有客户端及请求名额，借用资源不改变归属。

    调用方负责选择本次操作匹配的镜像、会话及认证隔离。网络协议调用持有同一个名额至
    调用收尾；内含的多跳是顺序请求。不使用会话默认身份补参，也不获取新凭证。
    """

    __slots__ = ("_raw",)

    def __init__(self, client: "KmoeClient", *, request_slots: Semaphore):
        super().__init__(client, request_slots)
        self._raw = _Passthrough(client, request_slots)

    async def aclose(self) -> None:
        """无自有资源需要关闭；客户端、会话和请求名额仍归注入方。"""

    @property
    def raw(self) -> _Passthrough:
        """只读协议调用面，和同名方法一起受同一个请求名额限制。"""
        return self._raw

    async def probe_mirror_checked(self, *fallbacks: str, book_url: Optional[str] = None, timeout: float = 2.0) -> str:
        return await _checked(self.probe_mirror, *fallbacks, book_url=book_url, timeout=timeout, mirror=True)

    async def login_checked(self, username: str, password: str) -> dict[str, str]:
        """只取登录凭证；验证和保存由账号调用方决定。"""
        return await _checked(self.login, username, password, login=True, retry_budget=query_retry_budget())

    async def account_for(self, *, credential: CredentialSnapshot) -> "AccountProfile":
        """验证显式凭证，只返回原协议资料，不写回或触发刷新。"""
        return await _checked(self.account, cookies=_cookies(credential), retry_budget=query_retry_budget())

    async def search_for(self, keyword: str, page: int = 1, *, credential: Optional[CredentialSnapshot] = None) -> "SearchPage":
        return await _checked(self.search, keyword, page, cookies=None if credential is None else _cookies(credential))

    async def followed_for(self, *, credential: CredentialSnapshot) -> tuple["BookInfo", ...]:
        return await _checked(self.followed, cookies=_cookies(credential), retry_budget=query_retry_budget())

    async def book_details_for(
        self,
        url: str,
        *,
        known_book: Optional["BookInfo"] = None,
        credential: Optional[CredentialSnapshot] = None,
        retry_budget: Optional[Iterator[float]] = None,
    ) -> "ProtocolBookDetails":
        # 详情两跳共用调用方的预算；独立增强调用则有自己的额度。空迭代器仍是耗尽状态。
        return await _checked(
            self.book_details,
            url,
            known_book=known_book,
            cookies=None if credential is None else _cookies(credential),
            retry_budget=query_retry_budget() if retry_budget is None else retry_budget,
        )

    async def refer_source_for(
        self,
        book: str,
        volume: str,
        *,
        credential: CredentialSnapshot,
        book_format: str = "epub",
        vip: bool = False,
        on_response: Optional[Callable[[], None]] = None,
        validate: Optional[Callable[[], None]] = None,
    ) -> "DownloadSource":
        """等候名额前固定凭证副本，获得名额后复核授权，只发送一次取链请求。"""
        cookies = _cookies(credential)
        async with self._request_slots:
            if validate is not None:
                validate()
            return await _checked(self._client.refer_source, book, volume, cookies=cookies, book_format=book_format, vip=vip, on_response=on_response)

    def direct_source_for(
        self, book: str, volume: str, *, credential: CredentialSnapshot, book_format: str = "epub", vip: bool = False
    ) -> "DownloadSource":
        try:
            return self.direct_source(book, volume, cookies=_cookies(credential), book_format=book_format, vip=vip)
        except _MAPPED as exc:
            error = _business_error(exc)
        raise error from None


async def open_gateway(client: "KmoeClient", *, request_slots: Semaphore) -> KmoeGateway:
    """提供统一的内部资源工厂形状；只组合 EngineContext 已准备的依赖。"""
    return KmoeGateway(client, request_slots=request_slots)
