"""认证、目录与详情组件。只依赖当前引擎，不保存操作、身份或结果。"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional, TypeVar, Union

from kmdr.kmoe.errors import KmoeError
from kmdr.kmoe.models import BookInfo, IncompleteRows

from .._runtime.context import component
from ..contracts import Authenticator, AuthProvider, Cataloger, Lister, shared_auth
from ..errors import BusinessError
from ..models import BookDetails
from ..requests import AuthRequest, CatalogRequest, ConnectionOptions, ListRequest
from ..views import AuthResult, CatalogPage, Notice
from .mirrors import select_site
from .urls import is_public_book_link

if TYPE_CHECKING:
    from kmdr.kmoe.client import BookDetails as ProtocolBookDetails

    from .._accounts.credentials import CredentialSnapshot
    from .._runtime.context import EngineContext
    from .mirrors import SelectedSite

_T = TypeVar("_T")


async def _query(call: Callable[..., Awaitable[_T]], /, *args, **kwargs) -> _T:
    # 增强网关处理已知协议异常；未知协议失败也不能以异常对象或连接信息越过业务边界。
    try:
        return await call(*args, **kwargs)
    except KmoeError:
        pass
    raise BusinessError(51) from None


async def _credential(context: "EngineContext", auth: Optional[AuthProvider]) -> Optional["CredentialSnapshot"]:
    if auth is None:
        return None
    result = await auth()
    return (await context.accounts()).snapshot(result.account)


def _follow_warnings(books: tuple[BookInfo, ...]) -> tuple[Notice, ...]:
    warnings = []
    if isinstance(books, IncompleteRows):
        warnings.append(Notice.FOLLOW_ROWS_SKIPPED)
    if any(not (book.author and book.status and book.last_update) for book in books):
        warnings.append(Notice.INCOMPLETE_METADATA)
    return tuple(warnings)


def _validate_catalog(request: CatalogRequest, auth: Optional[AuthProvider]) -> None:
    if request.keyword is None:
        if auth is None:
            raise BusinessError(21)
    elif type(request.page) is not int or request.page < 1:
        raise BusinessError(41)


async def _catalog(context: "EngineContext", site: "SelectedSite", request: CatalogRequest, auth: Optional[AuthProvider]) -> CatalogPage:
    if not site.allows_credentials:
        auth = None
    _validate_catalog(request, auth)
    credential = await _credential(context, auth)
    if request.keyword is None:
        if credential is None:
            raise BusinessError(21)
        books = await _query(site.credential_gateway().followed_for, credential=credential)
        return CatalogPage(books, warnings=_follow_warnings(books))
    page = await _query(site.gateway.search_for, request.keyword, request.page, credential=credential)
    return CatalogPage(page.books, page=page.page, total_pages=page.total_pages)


def _book_view(details: "ProtocolBookDetails") -> BookDetails:
    warnings = (Notice.INCOMPLETE_METADATA,) if isinstance(details.volumes, IncompleteRows) else ()
    return BookDetails(details.book, details.volumes, warnings=warnings)


async def _details(context: "EngineContext", site: "SelectedSite", request: ListRequest, auth: Optional[AuthProvider]) -> BookDetails:
    if not is_public_book_link(request.url):
        raise BusinessError(53, diagnostic="BOOK_URL_INVALID")
    from .gateway import query_retry_budget

    retry_budget = query_retry_budget()
    try:
        details = await _query(site.gateway.book_details_for, request.url, known_book=request.book, retry_budget=retry_budget)
    except BusinessError as exc:
        if exc.code != 44 or auth is None or not site.allows_credentials:
            raise
    else:
        return _book_view(details)
    # 原访问受限异常必须离开 except；认证或重查失败时不能把原异常链带到前端。
    credential = await _credential(context, auth)
    details = await _query(
        site.credential_gateway().book_details_for, request.url, known_book=request.book, credential=credential, retry_budget=retry_budget
    )
    return _book_view(details)


@component
class DefaultAuthenticator(Authenticator):
    """显式登录或在本站验证当前身份；认证与保存规则归 AccountStore。"""

    async def authenticate(self, request: AuthRequest) -> AuthResult:
        if request.username is not None and request.password is None:
            raise BusinessError(43)
        if request.username is not None and request.auto_save:
            # 选站也会等待网络。已有明确冲突时立即拒绝，选站后由存储再次检查和登记。
            (await self._context.accounts()).check_login(request.username)
        if request.username is None and self._context.access_policy is not None:
            # 服务没有交互登录路径。没有当前登录时，不能让匿名选站失败掩盖错误 21。
            self._context.restricted_root()
            accounts = await self._context.accounts()
            accounts.capture(await accounts.current_for_update())
        site = await select_site(self._context, request.connection, credentials_required=True)
        return await self._on_site(request, site)

    async def _on_site(self, request: AuthRequest, site: "SelectedSite") -> AuthResult:
        gateway = site.credential_gateway()
        accounts = await self._context.accounts()
        return await _query(accounts.authenticate, request, gateway)


@component
class CachedAuthenticator(Authenticator):
    """仅使用匹配且活跃的缓存身份，不降级为在线登录，不发起选站。"""

    async def authenticate(self, request: AuthRequest) -> AuthResult:
        if request.username is not None or request.password is not None:
            raise BusinessError(21)
        return (await self._context.accounts()).cached()


@component
class DefaultCataloger(Cataloger):
    async def catalog(self, request: CatalogRequest, auth: Optional[AuthProvider] = None) -> CatalogPage:
        _validate_catalog(request, auth)
        site = await select_site(self._context, request.connection, credentials_required=auth is not None)
        return await _catalog(self._context, site, request, auth)


@component
class DefaultLister(Lister):
    async def list(self, request: ListRequest, auth: Optional[AuthProvider] = None) -> BookDetails:
        site = await select_site(self._context, request.connection, book_url=request.url)
        return await _details(self._context, site, request, auth)


class _BoundAuth(Authenticator):
    """仅在本次组合查询中使用，不进入引擎组件缓存。"""

    def __init__(self, authenticator: DefaultAuthenticator, site: "SelectedSite"):
        self._authenticator = authenticator
        self._site = site

    async def authenticate(self, request: AuthRequest) -> AuthResult:
        return await self._authenticator._on_site(request, self._site)


@dataclass(frozen=True, repr=False)
class _QueryOperation:
    context: "EngineContext"
    site: "SelectedSite"
    connection: ConnectionOptions
    book_url: Optional[str]
    auth: Optional[AuthProvider]
    is_active: Callable[[], bool]

    def _check(self, connection: ConnectionOptions) -> None:
        if not self.is_active():
            raise BusinessError(11)
        if connection != self.connection:
            raise BusinessError(41)

    async def catalog(self, request: CatalogRequest) -> CatalogPage:
        self._check(request.connection)
        return await _catalog(self.context, self.site, request, self.auth)

    async def details(self, request: ListRequest) -> BookDetails:
        self._check(request.connection)
        if request.url != self.book_url:
            raise BusinessError(41)
        return await _details(self.context, self.site, request, self.auth)


@asynccontextmanager
async def query_operation(
    context: "EngineContext",
    authenticator: Optional[Union[DefaultAuthenticator, CachedAuthenticator]],
    auth_request: AuthRequest,
    *,
    book_url: Optional[str] = None,
) -> AsyncIterator[_QueryOperation]:
    """引擎内部复合查询：固定本次选站，共享认证并等待作用域收尾。

    匿名操作或陌生来源不启动认证；需要复用同一镜像做详情时预先传入书链。
    """
    if authenticator is not None and authenticator._context is not context:
        raise BusinessError(11)
    if isinstance(authenticator, DefaultAuthenticator) and auth_request.username is not None and auth_request.password is None:
        raise BusinessError(43)
    site = await select_site(context, auth_request.connection, book_url=book_url, credentials_required=authenticator is not None and book_url is None)
    active = True

    def is_active() -> bool:
        return active

    try:
        # shared_auth 进入时即启动任务，必须在创建作用域前阻止真实登录及资料查询。
        if authenticator is None or not site.allows_credentials:
            yield _QueryOperation(context, site, auth_request.connection, book_url, None, is_active)
        else:
            selected = _BoundAuth(authenticator, site) if isinstance(authenticator, DefaultAuthenticator) else authenticator
            async with shared_auth(selected, auth_request) as auth:
                try:
                    yield _QueryOperation(context, site, auth_request.connection, book_url, auth, is_active)
                finally:
                    active = False
    finally:
        active = False
