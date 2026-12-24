"""协议侧原始 URL 校验，不定义公开结果允许的链接后缀。"""

import re
from ipaddress import IPv4Address, IPv6Address
from urllib.parse import SplitResult, urlsplit

from yarl import URL

_DEFAULT_PORT = {"http": 80, "https": 443}
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def split_url(value: str) -> SplitResult:
    if any(ch.isspace() or ord(ch) < 32 or ch in "\\\x7f" for ch in value):
        raise ValueError("URL 含无效字符")
    return urlsplit(value)


def http_origin(parts: SplitResult, *, default_scheme: str = "") -> tuple[str, str, int]:
    """先校验原始来源，再比较规范的协议、主机和有效端口。"""
    scheme, host, port = parts.scheme or default_scheme, parts.hostname, parts.port
    if scheme not in _DEFAULT_PORT or not host or port == 0 or "%" in host or parts.username is not None or parts.password is not None:
        raise ValueError("HTTP(S) 来源无效")
    bracketed = ":" in host
    raw_host = parts.netloc if port is None else parts.netloc.rpartition(":")[0]
    if raw_host.lower() != (f"[{host}]" if bracketed else host):
        # urlsplit 对空端口或 IPv6 括号外的尾缀可能只返回看起来有效的主机。
        raise ValueError("HTTP(S) 来源的主机或端口无效")
    if bracketed:
        host = IPv6Address(host).compressed
    else:
        host = URL.build(scheme=scheme, host=host).raw_host
        if re.fullmatch(r"[0-9.]+", host):
            host = str(IPv4Address(host))
        elif len(host.removesuffix(".")) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in host.removesuffix(".").split(".")):
            raise ValueError("HTTP(S) 来源的主机名无效")
    return scheme, host, _DEFAULT_PORT[scheme] if port is None else port
