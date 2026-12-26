"""处理 MCP 报文前，逐次按原始 HTTP 请求头授权。"""

import re
import secrets
from argparse import Namespace
from ipaddress import ip_address

from kmdr.engine import BusinessError, ServiceToken

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_AUTHORITY = re.compile(r"(?:\[([0-9a-fA-F:.]+)\]|([a-zA-Z0-9.-]+))(?::([1-9][0-9]{0,4}))?")
_DEFAULT_PORT = {"http": 80, "https": 443}
_WILDCARDS = {"0.0.0.0": "127.0.0.1", "::": "::1"}


def _host(value: str) -> str:
    if not value.isascii() or len(value) > 253 or "%" in value:
        raise ValueError
    try:
        return str(ip_address(value))
    except ValueError:
        pass
    labels = value.lower().split(".")
    # 拒绝系统解析器可能当作八进制、十六进制或省略字段的 IPv4 地址。
    if not all(_LABEL.fullmatch(label) for label in labels) or all(re.fullmatch(r"[0-9]+|0x[0-9a-f]+", label) for label in labels):
        raise ValueError
    return value.lower()


def _authority(value: str, default_port: int = 80) -> tuple[str, int]:
    match = _AUTHORITY.fullmatch(value)
    if not match or (match[1] and ":" not in match[1]):
        raise ValueError
    host = _host(match[1] or match[2])
    port = int(match[3]) if match[3] else default_port
    if host in _WILDCARDS or port > 65535:
        raise ValueError
    return host, port


def _origin(value: str) -> tuple[str, str, int]:
    scheme, _, authority = value.partition("://")
    scheme = scheme.lower()
    if scheme not in _DEFAULT_PORT:
        raise ValueError
    return scheme, *_authority(authority, _DEFAULT_PORT[scheme])


class HttpPolicy:
    """只保留启动时核定的目标与来源，不缓存令牌、连接或请求身份。"""

    def __init__(self, args: Namespace):
        try:
            if type(args.host) is not str or type(args.port) is not int or not 1 <= args.port <= 65535:
                raise ValueError
            for entries in (args.allow_host, args.allow_origin):
                if not isinstance(entries, (list, tuple)) or not all(type(item) is str for item in entries):
                    raise ValueError
            host = _host(args.host)
            # 监听所有网卡时也只默认放行同地址族的回环目标。
            local = (_WILDCARDS.get(host, host), args.port)
            self._hosts = frozenset({local, *(_authority(item) for item in args.allow_host)})
            self._origins = frozenset({("http", *local), *(_origin(item) for item in args.allow_origin)})
        except ValueError:
            pass
        else:
            return
        # 解析异常可能含有误传的秘密，不能挂到公开错误链上。
        error = BusinessError(41)
        error.hint = "请核对监听主机、端口、允许的 Host 和 Origin，不能使用通配授权。"
        raise error

    def authorize(self, scope: dict, token: ServiceToken) -> int:
        """只信任实际 Host、Origin 和唯一的 Bearer 头，不解释转发头。"""
        headers = {b"host": [], b"origin": [], b"authorization": []}
        for name, value in scope["headers"]:
            name = name.lower()
            if name in headers:
                headers[name].append(value)

        hosts, origins, credentials = headers[b"host"], headers[b"origin"], headers[b"authorization"]
        try:
            if len(hosts) != 1 or _authority(hosts[0].decode("ascii")) not in self._hosts:
                return 421
        except ValueError:
            return 421
        try:
            if len(origins) > 1 or (origins and _origin(origins[0].decode("ascii")) not in self._origins):
                return 403
        except ValueError:
            return 403
        # 固定端点无需查询串；即使另有有效头，也不接收 URL 中的令牌。
        if scope.get("query_string") or len(credentials) != 1 or token is None:
            return 401
        scheme, _, value = credentials[0].partition(b" ")
        if scheme.lower() != b"bearer" or not secrets.compare_digest(value, token.value.encode("ascii")):
            return 401
        return 200
