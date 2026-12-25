"""引擎内的凭证池。每次查询从本引擎的账号存储取得成员，不保存可变凭证副本。"""

import asyncio
import time
from calendar import monthrange
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional

from .._site.mirrors import select_gateway
from ..errors import BusinessError
from ..requests import AccountListRequest, ConnectionOptions
from ..views import AccountListResult, AccountRef, Notice
from .credentials import CredentialSnapshot, CredentialStatus, Quota

if TYPE_CHECKING:
    from .._runtime.context import EngineContext
    from .._site.gateway import KmoeGateway
    from .store import AccountStore, CredentialUse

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


def recently_synced(value: CredentialSnapshot, is_vip: bool = True, cooldown: float = 10.0) -> bool:
    target = value.vip_quota if is_vip and value.vip_quota else value.user_quota
    return target.update_at is not None and time.time() - target.update_at < cooldown


def _workers(num_workers: int, ratio: float) -> int:
    return max(1, int(num_workers * ratio)) if 0 < ratio <= 1 else num_workers


@dataclass(eq=False, repr=False)
class Reservation:
    """一次尝试一个句柄。撤销、重复通知和传输回退都不重放已确认用量。"""

    account: AccountRef
    sent: "CredentialUse"
    _pool: "CredentialPool"

    def commit(self, is_vip: bool = True) -> None:
        self._pool._finish(self, commit=True, is_vip=is_vip)

    def rollback(self) -> None:
        self._pool._finish(self, commit=False)


class CredentialPool:
    """候选顺序独立于预留和执行名额。不同批次不能互相固定并发上限。"""

    def __init__(self, accounts: "AccountStore"):
        self._accounts = accounts
        self._closed = False
        self._rotation: dict[int, tuple[tuple[object, ...], int]] = {}
        self._reservations: dict[Reservation, float] = {}
        self._running: dict[object, int] = {}
        self._waiting: dict[object, asyncio.Event] = {}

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
        self, members: tuple[AccountRef, ...], *, by_account: Optional[dict[AccountRef, tuple[Notice, ...]]] = None, warnings: tuple[Notice, ...] = ()
    ) -> AccountListResult:
        self._check_open()
        notices = by_account or {}
        views = tuple(self._accounts.view(ref, warnings=notices.get(ref, ())) for ref in members)
        active = [view.available_mb for view in views if view.status == CredentialStatus.ACTIVE.value]
        total = None if None in active else sum(active, 0.0)
        return AccountListResult(views, total, warnings)

    async def refresh(
        self,
        context: "EngineContext",
        request: AccountListRequest,
        *,
        force: bool = False,
        preferred: Optional[AccountRef] = None,
        rebound: Optional[list[AccountRef]] = None,
    ) -> AccountListResult:
        """下载预览和列表共用逐账号处理；仅下载适用十秒冷却和本次临时降级。"""
        members = self.members()
        candidates = self.refresh_candidates(members, force=force)
        needed = None if force else self.needs_refresh
        if preferred is not None:
            skip = self._accounts.identity(preferred) if self._accounts.degraded(preferred) else None

            def needed(value):
                return self.needs_refresh(value) and not recently_synced(value)

            candidates = tuple(ref for ref in candidates if self._accounts.identity(ref) is not skip and needed(self._accounts.snapshot(ref)))
        if not candidates:
            return self.summary(members)

        gateway = await select_gateway(context, request.connection)
        slots = asyncio.Semaphore(request.num_workers)
        abort_batch = asyncio.Event()

        by_account: dict[AccountRef, tuple[Notice, ...]] = {}

        async def refresh_member(ref: AccountRef) -> tuple[Notice, ...]:
            async with slots:
                notices = await self._accounts.refresh_member(
                    ref, gateway, needed=needed, abort_batch=abort_batch, preferred=preferred, rebound=rebound
                )
            # 保存失败归入整次操作，刷新及资料诊断随成员返回，回调不进入共享刷新任务。
            by_account[ref] = tuple(notice for notice in notices if notice is not Notice.SAVE_FAILED)
            if request.on_refresh is not None:
                # 展示异常及并发移除导致的过期引用不影响其他账号。上面的真实取消仍直接传播。
                with suppress(Exception, asyncio.CancelledError):
                    request.on_refresh(self._accounts.view(ref, warnings=by_account[ref]))
            return notices

        tasks = []
        try:
            for ref in candidates:
                pending = refresh_member(ref)
                try:
                    tasks.append(asyncio.create_task(pending))
                except BaseException:
                    pending.close()
                    raise
            results = await asyncio.gather(*tasks)
        except BaseException:
            abort_batch.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        warnings = (Notice.SAVE_FAILED,) if any(Notice.SAVE_FAILED in notices for notices in results) else ()
        return self.summary(self._accounts.members(members), by_account=by_account, warnings=warnings)

    async def preview(
        self, account: AccountRef, context: "EngineContext", connection: ConnectionOptions, num_workers: int, per_cred_ratio: float
    ) -> tuple[Optional[float], tuple[Notice, ...]]:
        amount, warnings, _ = await self.preview_for_plan(account, context, connection, num_workers, per_cred_ratio)
        return amount, warnings

    async def preview_for_plan(
        self, account: AccountRef, context: "EngineContext", connection: ConnectionOptions, num_workers: int, per_cred_ratio: float
    ) -> tuple[Optional[float], tuple[Notice, ...], AccountRef]:
        refresh_limit = max(1, _workers(num_workers, per_cred_ratio) // 3)
        rebound: list[AccountRef] = []
        listing = await self.refresh(context, AccountListRequest(refresh_limit, connection), preferred=account, rebound=rebound)
        if rebound:
            account = rebound[0]
        primary = self._accounts.view(account)
        amounts = [primary.available_mb]
        warnings = list(listing.warnings)
        for member in listing.accounts:
            if member.username != primary.username and member.status == CredentialStatus.ACTIVE.value:
                amounts.append(member.available_mb)
            warnings.extend(member.warnings)
        warnings.extend(await self._accounts.save())
        return (None if None in amounts else sum(amounts, 0.0)), tuple(dict.fromkeys(warnings)), account

    def candidates(self, preferred: Optional[AccountRef] = None) -> Iterator[AccountRef]:
        """首选不消耗轮转位置。每轮读取最新成员，仅沿用组成未变的同级游标。"""
        self._check_open()
        tried = set()
        if preferred is not None and self._accounts.candidate(preferred):
            tried.add(self._accounts.snapshot(preferred).username)
            yield preferred
        groups: dict[int, list[AccountRef]] = {}
        for ref in self.members():
            value = self._accounts.snapshot(ref)
            if value.status is CredentialStatus.ACTIVE:
                groups.setdefault(value.order if value.order is not None else 1, []).append(ref)
        for order in self._rotation.keys() - groups.keys():
            del self._rotation[order]
        for order in sorted(groups):
            group = groups[order]
            identities = tuple(self._accounts.identity(ref) for ref in group if self._accounts.candidate(ref))
            previous, start = self._rotation.get(order, ((), 0))
            if previous != identities:
                start = 0
            self._rotation[order] = identities, (start + 1) % len(group)
            for ref in group[start:] + group[:start]:
                if self._accounts.candidate(ref):
                    name = self._accounts.snapshot(ref).username
                    if name not in tried:
                        tried.add(name)
                        yield ref

    def reserved(self, ref: AccountRef) -> float:
        self._check_open()
        identity = self._accounts.identity(ref)
        return sum((size for tx, size in self._reservations.items() if self._accounts.settlement_identity(tx.account) is identity), 0.0)

    def available(self, ref: AccountRef) -> Optional[float]:
        value = self._accounts.snapshot(ref)
        return value.quota_remaining - self.reserved(ref) if value.quota_known else None

    def reserve(self, ref: AccountRef, size_mb: float) -> Optional[Reservation]:
        self._check_open()
        if not self._accounts.candidate(ref):
            return None
        remaining = self.available(ref)
        if remaining is not None and remaining < size_mb:
            return None
        tx = Reservation(self._accounts.bind_attempt(ref), self._accounts.capture(ref), self)
        self._reservations[tx] = size_mb
        return tx

    def _finish(self, tx: Reservation, *, commit: bool, is_vip: bool = True) -> None:
        if tx not in self._reservations:
            return
        amount = self._reservations.pop(tx)
        if commit:
            self._accounts.commit(tx.account, amount, is_vip)

    async def _resync(self, ref: AccountRef, gateway: "KmoeGateway", warn: Optional[Callable[[Notice], None]]) -> None:
        # 不依赖是否预留成功：即使本次必须跳过该候选，刷新结果也应报告给发起它的卷。
        notices = await self._accounts.refresh_member(ref, gateway, needed=lambda value: not recently_synced(value), abort_batch=asyncio.Event())
        if warn is not None:
            for notice in notices:
                warn(notice)

    async def exhausted(self, tx: Reservation, gateway: "KmoeGateway", *, warn: Optional[Callable[[Notice], None]] = None) -> None:
        """明确拒绝只改变可选状态，不推断站点是否扣费，也不重试本轮同一账号。"""
        if self._accounts.mark_exhausted(tx.account, tx.sent):
            await self._resync(tx.account, gateway, warn)
            if self._accounts.candidate(tx.account):
                remaining = self.available(tx.account)
                if remaining is None or remaining < 0.1:
                    self._accounts.mark_exhausted(tx.account, tx.sent)

    @asynccontextmanager
    async def attempt(
        self,
        ref: AccountRef,
        size_mb: float,
        gateway: "KmoeGateway",
        num_workers: int,
        per_cred_ratio: float,
        *,
        warn: Optional[Callable[[Notice], None]] = None,
    ) -> AsyncIterator[Optional[Reservation]]:
        self._check_open()
        if not self._accounts.candidate(ref):
            yield None
            return
        key = self._accounts.identity(ref)
        limit = _workers(num_workers, per_cred_ratio)
        while self._running.get(key, 0) >= limit:
            await self._waiting.setdefault(key, asyncio.Event()).wait()
        self._running[key] = self._running.get(key, 0) + 1
        tx = None
        try:
            if self._accounts.candidate(ref):
                remaining = self.available(ref)
                if remaining is not None and remaining < size_mb:
                    await self._resync(ref, gateway, warn)
                tx = self.reserve(ref, size_mb)
            yield tx
        finally:
            if tx is not None:
                tx.rollback()
            self._running[key] -= 1
            if not self._running[key]:
                del self._running[key]
            waiting = self._waiting.pop(key, None)
            if waiting is not None:
                waiting.set()

    async def aclose(self) -> None:
        self._closed = True
