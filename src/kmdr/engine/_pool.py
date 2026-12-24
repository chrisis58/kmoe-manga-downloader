"""引擎内的凭证池。每次查询从本引擎的账号存储取得成员，不保存可变凭证副本。"""

import time
from calendar import monthrange
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from ._credentials import CredentialSnapshot, CredentialStatus, Quota
from .errors import BusinessError
from .views import AccountListResult, AccountRef, Notice

if TYPE_CHECKING:
    from ._accounts import AccountStore

_SITE_TIME = timezone(timedelta(hours=8))


def _reset_due(quota: Quota, now: float) -> bool:
    if not quota.update_at:
        return True
    try:
        last = datetime.fromtimestamp(quota.update_at, _SITE_TIME)
        year, month = last.year, last.month
        if last.day >= quota.reset_day:
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        day = min(quota.reset_day, monthrange(year, month)[1])
        return now >= datetime(year, month, day, tzinfo=_SITE_TIME).timestamp()
    except (OSError, OverflowError, ValueError):
        # 旧时间或重置日无法用于计算时，在线重查而不是自行恢复额度。
        return True


def _needs_refresh(value: CredentialSnapshot, now: float) -> bool:
    if value.status is CredentialStatus.DISABLED:
        return False
    last = value.user_quota.update_at
    if not value.quota_known or last is None or last < now - 3 * 86400:
        return True
    quotas = (value.user_quota, value.vip_quota) if value.vip_quota else (value.user_quota,)
    if sum(quota.unsynced_usage for quota in quotas) > 100:
        return True
    return value.status is CredentialStatus.QUOTA_EXCEEDED and any(_reset_due(quota, now) for quota in quotas)


class CredentialPool:
    """只持有稳定的账号存储；列表请求的刷新并发不固化在池中。"""

    def __init__(self, accounts: "AccountStore"):
        self._accounts = accounts
        self._closed = False

    def _check_open(self) -> None:
        if self._closed:
            raise BusinessError(11)

    def members(self) -> tuple[AccountRef, ...]:
        self._check_open()
        return self._accounts.members()

    def needs_refresh(self, value: CredentialSnapshot) -> bool:
        self._check_open()
        return _needs_refresh(value, time.time())

    def refresh_candidates(self, members: tuple[AccountRef, ...], *, force: bool) -> tuple[AccountRef, ...]:
        self._check_open()
        if force:
            return members
        now = time.time()
        return tuple(ref for ref in members if _needs_refresh(self._accounts.snapshot(ref), now))

    def summary(
        self, members: tuple[AccountRef, ...], *, failed: frozenset[AccountRef] = frozenset(), warnings: tuple[Notice, ...] = ()
    ) -> AccountListResult:
        self._check_open()
        views = tuple(self._accounts.view(ref, warnings=(Notice.REFRESH_FAILED,) if ref in failed else ()) for ref in members)
        active = [view.available_mb for view in views if view.status == CredentialStatus.ACTIVE.value]
        total = None if None in active else sum(active, 0.0)
        return AccountListResult(views, total, warnings)

    async def aclose(self) -> None:
        self._closed = True
