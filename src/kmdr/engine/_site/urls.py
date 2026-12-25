"""站点地址的公开边界：镜像只展示来源，书页只能原样通过或整体拒绝。"""

import re
from ipaddress import IPv4Address, IPv6Address
from typing import Optional
from urllib.parse import SplitResult, urlsplit

_BOOK_PATH = re.compile(r"(?:/|\./)?(?:m/)?c/[A-Za-z0-9]+\.htm")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _split(value: str) -> Optional[SplitResult]:
    # 不允许解析器悄悄去掉控制字符；NFKC 等错误的异常文本可能含完整凭据。
    if type(value) is not str or re.search(r"[\x00-\x20\x7f\\]", value):
        return None
    try:
        return urlsplit(value)
    except ValueError:
        return None


def _authority(url: SplitResult) -> str:
    """只从校验过的主机和数值端口重建，不返回原 netloc 或其切片。"""
    try:
        host, port = url.hostname, url.port
        if not host or port == 0 or "%" in host:
            return ""
        if ":" in host:
            IPv6Address(host)
            host = f"[{host}]"
        elif re.fullmatch(r"[0-9.]+", host):
            IPv4Address(host)
        elif len(host) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in host.removesuffix(".").split(".")):
            return ""
    except ValueError:
        return ""

    # urlsplit 可能接受空端口、括号外尾缀等歧义形式，不能只检查 hostname。
    authority = url.netloc.rpartition("@")[2]
    raw_host = authority if port is None else authority.rpartition(":")[0]
    if not authority.isascii() or raw_host.lower() != host:
        return ""
    return host if port is None else f"{host}:{port}"


def public_origin(value: str) -> str:
    url = _split(value)
    if url is None or url.scheme not in ("http", "https"):
        return ""
    authority = _authority(url)
    return f"{url.scheme}://{authority}" if authority else ""


def is_public_book_link(value: str) -> bool:
    url = _split(value)
    if url is None or url.scheme not in ("", "http", "https") or url.username is not None:
        return False
    if (url.scheme or value.startswith("//")) and not _authority(url):
        return False
    # 仅接受已知来源与页面锚点的原始写法；拒绝重复键、编码混入及额外参数。
    return (
        _BOOK_PATH.fullmatch(url.path) is not None
        and ("?" not in value or url.query == "from=search")
        and ("#" not in value or url.fragment == "volumes")
    )
