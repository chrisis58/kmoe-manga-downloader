"""不可变的凭证值：站点、配置和账号引用都不持有可修改的 Cookie 或额度。"""

import math
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from kmdr.kmoe._account import AccountProfile, RemoteAllowance


class CredentialStatus(Enum):
    ACTIVE = "active"
    INVALID = "invalid"
    QUOTA_EXCEEDED = "quota_exceeded"
    DISABLED = "disabled"
    TEMPORARILY = "temporarily"


@dataclass(frozen=True)
class Quota:
    reset_day: int
    total: float
    used: float
    unsynced_usage: float = 0.0
    update_at: Optional[float] = None

    def __post_init__(self):
        if type(self.reset_day) is not int:
            raise ValueError("额度重置日无效")
        for value in (self.total, self.used, self.unsynced_usage, self.update_at if self.update_at is not None else 0):
            if type(value) not in (float, int) or not math.isfinite(value):
                raise ValueError("额度字段无效")

    @property
    def remaining(self) -> float:
        return max(0.0, self.total - self.used - self.unsynced_usage)


@dataclass(frozen=True)
class CredentialSnapshot:
    """只读内部快照。仅有 Cookie 的登录没有稳定用户名；未知余额不按零投影。"""

    cookies: Mapping[str, str] = field(repr=False, metadata={"sensitive": True})
    username: Optional[str] = None
    nickname: Optional[str] = None
    level: int = 0
    user_quota: Quota = Quota(1, 0, 0)
    vip_quota: Optional[Quota] = None
    quota_known: bool = False
    status: CredentialStatus = CredentialStatus.ACTIVE
    order: Optional[int] = None
    note: Optional[str] = None

    def __post_init__(self):
        if not isinstance(self.cookies, Mapping) or any(type(k) is not str or type(v) is not str for k, v in self.cookies.items()):
            raise ValueError("凭证格式无效")
        if any(value is not None and type(value) is not str for value in (self.username, self.nickname, self.note)):
            raise ValueError("账号字段无效")
        if type(self.level) is not int or type(self.quota_known) is not bool or (self.order is not None and type(self.order) is not int):
            raise ValueError("账号属性无效")
        object.__setattr__(self, "cookies", MappingProxyType(dict(self.cookies)))

    @property
    def quota_remaining(self) -> float:
        return self.user_quota.remaining + (self.vip_quota.remaining if self.vip_quota else 0)

    def charged(self, amount: float, is_vip: bool) -> "CredentialSnapshot":
        """沿用优先计入 VIP 的规则。update_at 只代表远端同步，不能在此延长冷却。"""
        target = self.vip_quota if is_vip and self.vip_quota else self.user_quota
        updated = replace(target, unsynced_usage=target.unsynced_usage + amount)
        return replace(self, vip_quota=updated) if target is self.vip_quota else replace(self, user_quota=updated)

    def degraded(self) -> "CredentialSnapshot":
        """仅供本次预检使用的副本，不携带旧余额、耗尽结论或新的同步时间。"""
        return replace(self, quota_known=False, user_quota=Quota(1, 0, 0), vip_quota=None, status=CredentialStatus.ACTIVE)

    def verified(self, profile: "AccountProfile") -> "CredentialSnapshot":
        """响应中的昵称仅作展示，绝不据此推断登录名。"""
        now = time.time()

        def quota(value: Optional["RemoteAllowance"]) -> Quota:
            if value is None:
                return Quota(1, 0, 0, update_at=now)
            return Quota(value.reset_day, value.total, value.used, update_at=now)

        ordinary = quota(profile.ordinary)
        vip = quota(profile.vip) if profile.is_vip else None
        known = profile.ordinary is not None and (not profile.is_vip or profile.vip is not None)
        available = ordinary.remaining + (vip.remaining if vip else 0)
        return replace(
            self,
            cookies=profile.cookies,
            nickname=profile.nickname,
            level=profile.level,
            user_quota=ordinary,
            vip_quota=vip,
            quota_known=known,
            status=CredentialStatus.ACTIVE if not known or available > 0.1 else CredentialStatus.QUOTA_EXCEEDED,
        )
