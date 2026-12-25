"""账号快照投影。仅读取允许公开的标量，绝不递归复制凭证或网络对象。"""

from ..views import AccountView, Notice, QuotaView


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
