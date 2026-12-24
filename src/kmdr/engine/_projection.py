"""内部快照投影。仅读取允许公开的标量，绝不递归复制账号、选项或网络对象。"""

from collections.abc import Mapping

from ._urls import public_origin
from .views import AccountView, ConfigView, Notice, QuotaView


def _text(value):
    return value if type(value) is str else None


def _number(value):
    return value if type(value) in (int, float) else None


def account_view(credential, *, warnings: tuple[Notice, ...] = ()) -> AccountView:
    known = credential.quota_known

    def quota(value):
        if value is None:
            return None
        if not known:
            return QuotaView(None)
        return QuotaView(_number(value.remaining), _number(value.total), _number(value.used), _number(value.reset_day))

    return AccountView(
        username=_text(credential.username) if credential.username != "__FROM_COOKIE__" else None,
        status=_text(credential.status.value) or "unknown",
        available_mb=_number(credential.quota_remaining) if known else None,
        nickname=_text(credential.nickname),
        level=_number(credential.level),
        order=_number(credential.order),
        note=_text(credential.note),
        last_sync=_number(credential.user_quota.update_at),
        user_quota=quota(credential.user_quota),
        vip_quota=quota(credential.vip_quota),
        warnings=warnings,
    )


def config_view(base_url: str, options: Mapping) -> ConfigView:
    def option(key, expected):
        value = options.get(key)
        return value if type(value) is expected else None

    return ConfigView(
        base_url=public_origin(base_url),
        dest=option("dest", str),
        format=option("format", str),
        retry=option("retry", int),
        num_workers=option("num_workers", int),
        proxy_display="已设置" if options.get("proxy") else None,
        callback_configured=bool(options.get("callback")),
    )
