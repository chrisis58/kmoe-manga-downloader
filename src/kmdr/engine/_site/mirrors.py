"""按操作选择镜像并判断凭证授权；会话与授权均不属于公开结果。"""

from dataclasses import dataclass
from ipaddress import IPv6Address
from typing import TYPE_CHECKING, Optional
from urllib.parse import urlsplit

from kmdr.kmoe.errors import KmoeError

from ..errors import BusinessError
from ..requests import ConnectionOptions
from .urls import is_public_book_link, public_origin

if TYPE_CHECKING:
    from .._runtime.context import EngineContext
    from .gateway import KmoeGateway

_DEFAULT_MIRRORS = ("https://kxx.moe", "https://kxo.moe", "https://koz.moe", "https://mox.moe")


def is_trusted(origin: str, confirmed: Optional[str]) -> bool:
    """每次交付凭证前按已规范化的真实来源和当前确认记录复核。"""
    return origin in _DEFAULT_MIRRORS or (bool(confirmed) and origin == confirmed)


@dataclass(frozen=True, repr=False)
class SelectedSite:
    """本次选中的来源及授权；不要把可接收凭证的判断挂到共享网关上。"""

    origin: str
    gateway: "KmoeGateway"
    allows_credentials: bool

    def credential_gateway(self) -> "KmoeGateway":
        """在该来源允许认证时交还网关；不授权其他目的地或重定向。"""
        if not self.allows_credentials:
            raise BusinessError(21)
        return self.gateway


def _mirror_origin(value: str) -> str:
    source = public_origin(value)
    if not source:
        return ""
    parts = urlsplit(source)
    host = parts.hostname
    if ":" in host:
        host = f"[{IPv6Address(host).compressed}]"
    port = parts.port
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None and port != (443 if parts.scheme == "https" else 80) else "")


def _configured_origin(value: str) -> str:
    origin = _mirror_origin(value)
    if not origin:
        return ""
    parts = urlsplit(value)
    return origin if parts.username is None and parts.path in ("", "/") and "?" not in value and "#" not in value else ""


def book_origin(book_url: str, configured: str) -> str:
    """书链校验与选站按相同规则补全协议；无来源的相对路径返回空字符串。"""
    if book_url.startswith("//"):
        book_url = f"{urlsplit(configured or _DEFAULT_MIRRORS[0]).scheme}:{book_url}"
    return _mirror_origin(book_url)


async def select_site(
    context: "EngineContext", connection: ConnectionOptions, *, book_url: Optional[str] = None, credentials_required: bool = False
) -> SelectedSite:
    """按书链来源、配置偏好、默认及备用选站；探测一律匿名。

    仅显式确认的当前镜像和内置镜像可接收应用凭证；受限模式即使匿名也只探测这些来源。
    """
    restricted = getattr(context, "access_policy", None) is not None
    if restricted:
        context.restricted_root()
    elif book_url is not None and not is_public_book_link(book_url):
        raise BusinessError(53, diagnostic="BOOK_URL_INVALID")
    config = await context.config()
    if restricted and book_url is not None:
        context.validate_book_url(book_url, config)
    configured = _configured_origin(config.base_url)
    confirmed = config.confirmed_mirror_origin
    effective = config.effective_connection(connection)
    trusted = {*_DEFAULT_MIRRORS}
    if configured and confirmed == configured:
        trusted.add(configured)
    source = book_origin(book_url or "", configured)
    trusted_only = restricted or credentials_required
    candidates = tuple(dict.fromkeys(value for value in (source, configured, *_DEFAULT_MIRRORS) if value and (not trusted_only or value in trusted)))
    primary, *fallbacks = candidates
    probe = await context.gateway(primary, effective)
    try:
        chosen = _configured_origin(await probe.probe_mirror_checked(*fallbacks))
    except KmoeError:
        chosen = ""
    # 不信任非候选重定向或任意地址。协议返回 origin 的规范字符串，端口保留与否不影响匹配。
    if chosen not in candidates:
        raise BusinessError(11)
    gateway = probe if chosen == primary else await context.gateway(chosen, effective)
    # 选站期间可能切换镜像。需要选站时和交付时都已授权，探测本身不能授予权限。
    if restricted:
        context.check_site(chosen)
    still_trusted = is_trusted(chosen, config.confirmed_mirror_origin)
    return SelectedSite(chosen, gateway, chosen in trusted and still_trusted)


async def select_gateway(context: "EngineContext", connection: ConnectionOptions, *, book_url: Optional[str] = None) -> "KmoeGateway":
    """供必须携带凭证的操作使用；可匿名的调用方先保留 `select_site` 的选择结果。"""
    return (await select_site(context, connection, book_url=book_url, credentials_required=True)).credential_gateway()
