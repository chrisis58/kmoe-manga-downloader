"""当前引擎内的账号归属、凭证快照与登录保存，不依赖旧配置单例。"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Optional, TypeVar
from weakref import WeakKeyDictionary, WeakSet

from kmdr.kmoe.errors import KmoeError

from .._config.store import ConfigStore
from ..errors import AccountBusyError, BusinessError
from ..requests import AddAccountRequest, AuthRequest, UpdateAccountRequest
from ..views import AccountRef, AccountView, AuthResult, Notice, OperationResult, Verification
from .credentials import CredentialSnapshot, CredentialStatus
from .projection import account_view
from .refresh import Refreshed, Refreshes, Requirement, Scope

if TYPE_CHECKING:
    from .._site.gateway import KmoeGateway

_T = TypeVar("_T")
_LOGIN = object()


async def _account_request(request: Awaitable[_T]) -> _T:
    """保留增强网关的业务码和取消，未分类的协议错误只报告站点请求失败。"""
    try:
        return await request
    except KmoeError:
        pass
    # 离开异常处理器再抛出，避免 __context__ 携带原响应或凭证。
    raise BusinessError(51) from None


def _stable_name(name: Optional[str]) -> Optional[str]:
    return name if name and name.strip() not in ("", "__FROM_COOKIE__") else None


@dataclass(eq=False)
class _ReadOnlyBalance:
    """不写回的资料副本仍须反映同代次后续确认的用量，不修改已发布的视图。"""

    value: Optional[CredentialSnapshot]


@dataclass(eq=False)
class _Account:
    """登录和成员可指向同一个槽；已发出的快照不会随槽内值替换而改变。"""

    credential: CredentialSnapshot
    temporary: bool = False
    generation: object = field(default_factory=object)
    origin: object = field(default_factory=object)
    identity: object = field(default_factory=object)
    committed_at: Optional[float] = None
    balances: WeakSet = field(default_factory=WeakSet, repr=False)
    merged_into: Optional["_Account"] = field(default=None, repr=False)

    @property
    def domain(self) -> object:
        return _stable_name(self.credential.username) or self.origin

    def adopt(self, value: CredentialSnapshot, *, login: bool = False, verified: bool = False) -> None:
        previous = self.credential
        # 代次属于凭证而非整个资料快照。额度和备注变化不能让在途验证失效。
        if login or previous.cookies != value.cookies or (previous.status is CredentialStatus.INVALID) != (value.status is CredentialStatus.INVALID):
            self.generation = object()
        if login or verified:
            for balance in self.balances:
                balance.value = None  # 后续远端成功，使用新的共享余额。
            self.balances.clear()
        self.credential = value

    def owner(self) -> "_Account":
        """仅为结算跟随已验证的来源收敛；不得据此转授凭证。"""
        account = self
        while account.merged_into is not None:
            account = account.merged_into
        return account


@dataclass(frozen=True, repr=False)
class CredentialUse:
    """发送请求时一起取得；响应回来时不能再通过用户名或当前 Cookie 倒推。"""

    credential: CredentialSnapshot
    generation: object
    source: Optional[_Account] = field(default=None, compare=False)


@dataclass(eq=False, repr=False)
class _Observation:
    domain: object
    seen: dict[_Account, CredentialUse]


@dataclass(frozen=True, repr=False)
class _Reference:
    account: _Account
    generation: Optional[object] = None
    verification: Optional[Verification] = None
    temporary: Optional[_ReadOnlyBalance] = None


class AccountStore:
    def __init__(self, config: ConfigStore):
        self._config = config
        self._refreshes = Refreshes()
        self._closed = False
        self._refs: WeakKeyDictionary[AccountRef, _Reference] = WeakKeyDictionary()
        self._temporary: WeakSet[_Account] = WeakSet()
        self._removed: WeakSet[_Account] = WeakSet()
        self._observations: set[_Observation] = set()
        self._writes: dict[asyncio.Event, frozenset[object]] = {}
        self._members = [_Account(value) for value in config.members]
        self._current: Optional[_Account] = None
        login = config.login
        if login is not None:
            login = replace(login, username=_stable_name(login.username))
            self._current = self._matching(login) or _Account(login)

    def _check_open(self) -> None:
        if self._closed:
            raise BusinessError(11)

    def _blocker(self, keys: frozenset[object]) -> Optional[asyncio.Event]:
        # 空集合是全部重置。不同账号不互斥，也不把纯配置写入算作账号管理。
        return next((done for done, active in self._writes.items() if not keys or not active or keys & active), None)

    def _check_write(self, keys: frozenset[object]) -> None:
        self._refreshes.check_running()
        if self._blocker(keys) is not None or self._refreshes.updating(keys):
            raise AccountBusyError()

    def check_login(self, username: str) -> None:
        self._check_write(frozenset((_LOGIN, username)))

    @contextmanager
    def _write(self, *affected: object, notification: bool = False) -> Iterator[None]:
        """先同步检查、登记，后执行与写回；失效通知必须立即撤销，即使远端验证仍在进行。"""
        keys = frozenset(affected)
        if not notification:
            self._check_write(keys)
        done = asyncio.Event()
        self._writes[done] = keys
        try:
            yield
        finally:
            del self._writes[done]
            done.set()

    def _affected(self, account: _Account) -> frozenset[object]:
        return frozenset((account.domain, _LOGIN) if account is self._current else (account.domain,))

    async def current_for_update(self) -> AccountRef:
        while True:
            self._refreshes.check_running()
            keys = self._affected(self._current) if self._current else frozenset((_LOGIN,))
            blocker = self._blocker(keys)
            if blocker is None:
                ref = self.current()
                if ref is None:
                    raise BusinessError(21)
                return ref
            await blocker.wait()

    def _matching(self, value: CredentialSnapshot) -> Optional[_Account]:
        # 同名并不代表同一份凭证。缺少可靠身份时即使 Cookie 相同也不关联旧占位记录。
        if value.username is not None:
            for account in (self._current, *self._members):
                if account and account.credential.username == value.username and account.credential.cookies == value.cookies:
                    return account
        return None

    def _issue(self, link: _Reference) -> AccountRef:
        ref = AccountRef()
        self._refs[ref] = link
        return ref

    def _reference(self, account: _Account, verification: Optional[Verification] = None) -> AccountRef:
        # 登录/成员查询是槽引用。操作授权则只能解析到验证时的那一代，不能随槽换号。
        return self._issue(_Reference(account, account.generation if verification else None, verification))

    @contextmanager
    def _observe(self, domain: object) -> Iterator[_Observation]:
        """只在在途期间保留可能收敛的来源，包括请求发出后首次签出的临时身份。"""
        seen = {
            account: CredentialUse(account.credential, account.generation)
            for account in (self._current, *self._members, *self._temporary)
            if account is not None and account.domain == domain
        }
        observed = _Observation(domain, seen)
        self._observations.add(observed)
        try:
            yield observed
        finally:
            self._observations.remove(observed)

    def _destination(self, value: CredentialSnapshot, observed: _Observation) -> Optional[_Account]:
        """返回的 Cookie 未必是发出的 Cookie。原目标换走、撤销、换回同值也不能套用旧结果。"""
        for account, previous in observed.seen.items():
            if previous.credential.cookies == value.cookies:
                self._check_generation(account, previous.generation)
                return account
        match = self._matching(value)
        if match is not None:
            # 目标是请求期间才出现的新身份，不能将这次查询算在其名下。
            self._check_generation(match, None)
        return None

    def _readonly(self, value: CredentialSnapshot, target: Optional[_Account], domain: object) -> _Reference:
        if target is None:
            target = _Account(value, temporary=True, origin=domain)
            self._temporary.add(target)
            # 两个独立请求可能首次取得相同 Cookie。即使先到者被撤销或释放，后到者仍须核对其原代次。
            for observed in self._observations:
                if observed.domain == domain:
                    observed.seen[target] = CredentialUse(value, target.generation)
        if target.credential.status is CredentialStatus.INVALID:
            raise BusinessError(21)
        # 资料不写回；撤销权属于实际凭证。同一次验证的所有等待者持有同一个授权。
        balance = _ReadOnlyBalance(value)
        target.balances.add(balance)
        return _Reference(target, target.generation, Verification.ONLINE, balance)

    def current(self) -> Optional[AccountRef]:
        self._check_open()
        return self._reference(self._current) if self._current else None

    def members(self, previous: tuple[AccountRef, ...] = ()) -> tuple[AccountRef, ...]:
        self._check_open()
        # 查询期间登录与成员可能收敛。仅同一个成员沿用原引用及其逐行警告。
        existing = {self._refs[ref].account: ref for ref in previous}
        return tuple(existing.get(account) or self._reference(account) for account in self._members)

    def _selected(self, account: _Account) -> bool:
        return account is self._current or account in self._members

    def _resolve(self, ref: AccountRef) -> _Account:
        self._check_open()
        link = self._refs.get(ref) if type(ref) is AccountRef else None
        if link is None:
            raise BusinessError(21)
        account = link.account
        if not account.temporary and not self._selected(account):
            raise BusinessError(21)
        if link.generation is not None and (link.generation is not account.generation or account.credential.status is CredentialStatus.INVALID):
            raise BusinessError(21)
        return account

    def snapshot(self, ref: AccountRef) -> CredentialSnapshot:
        """只接受本存储签发的原对象，不根据展示字段、用户名或引用值重建授权。"""
        value = self._resolve(ref).credential
        link = self._refs[ref]
        if link.verification is Verification.DEGRADED:
            return value.degraded()
        if link.temporary is not None and link.temporary.value is not None:
            return link.temporary.value
        return value

    def capture(self, ref: AccountRef) -> CredentialUse:
        """在实际发送前固定身份，过期授权不能借用同名账号或下一代凭证。"""
        value = self.snapshot(ref)
        if not value.cookies or value.status is CredentialStatus.INVALID:
            raise BusinessError(21)
        account = self._refs[ref].account
        return CredentialUse(value, account.generation, account)

    def validate_attempt(self, sent: CredentialUse) -> None:
        """在途尝试不随池成员管理切号；已失效、换代或合并的原凭证不得再发起请求。"""
        self._check_open()
        account = sent.source
        if account is None or account.generation is not sent.generation or account.merged_into is not None:
            raise BusinessError(21)
        if not (self._selected(account) or account in self._temporary or account in self._removed):
            raise BusinessError(21)
        if account.credential.status is CredentialStatus.INVALID or account.credential.cookies != sent.credential.cookies:
            raise BusinessError(21)

    def settlement_identity(self, ref: AccountRef) -> object:
        return self._refs[ref].account.owner().identity

    def identity(self, ref: AccountRef) -> object:
        """同一个账号槽共用预留与并发计数。只交出标识，不交出可写账号。"""
        return self._resolve(ref).identity

    def degraded(self, ref: AccountRef) -> bool:
        self._resolve(ref)
        return self._refs[ref].verification is Verification.DEGRADED

    def candidate(self, ref: AccountRef) -> bool:
        """池候选必须仍是成员；首选授权可来自池外，且必须保留本次降级范围。"""
        try:
            value = self.snapshot(ref)
        except BusinessError as exc:
            if exc.code == 21:
                return False
            raise
        link = self._refs[ref]
        return bool(value.cookies) and value.status is CredentialStatus.ACTIVE and (link.verification is not None or link.account in self._members)

    def bind_attempt(self, ref: AccountRef) -> AccountRef:
        account = self._resolve(ref)
        return ref if self._refs[ref].generation is not None else self._reference(account, Verification.CACHED)

    def _stage_usage(self, account: _Account, value: CredentialSnapshot) -> None:
        account.adopt(value)
        if account in self._members:
            self._config.stage_member(self._members.index(account), value)

    def commit(self, ref: AccountRef, amount: float, is_vip: bool) -> None:
        """结算原槽，不按名字回查；已移除的记录不能因迟到的结算重新加入池。"""
        self._check_open()
        account = self._refs[ref].account.owner()
        self._stage_usage(account, account.credential.charged(amount, is_vip))
        for balance in account.balances:
            balance.value = balance.value.charged(amount, is_vip)
        account.committed_at = time.time()

    def mark_exhausted(self, ref: AccountRef, sent: CredentialUse) -> bool:
        self._check_open()
        account = self._refs[ref].account
        if account.generation is not sent.generation or not self._selected(account):
            return False
        self._stage_usage(account, replace(account.credential, status=CredentialStatus.QUOTA_EXCEEDED))
        return True

    def _reject(self, sent: CredentialUse) -> bool:
        self._check_open()
        for account in (self._current, *self._members):
            if account is None or account.generation is not sent.generation:
                continue
            value = account.credential
            if value.username != sent.credential.username or value.cookies != sent.credential.cookies or value.status is CredentialStatus.INVALID:
                break
            account.adopt(replace(value, status=CredentialStatus.INVALID))
            if account in self._members:
                self._config.stage_member(self._members.index(account), account.credential)
            elif account is self._current:
                # 单独保存的 Cookie 没有可持久化的状态字段，不能在重启时当成有效登录。
                self._config.stage_login(None)
            return True
        return False

    async def invalidate(self, sent: CredentialUse) -> OperationResult:
        """仅处理实际发出且仍然有效的身份；先同步撤销代次，再等待保存。"""
        current = self._current is not None and self._current.generation is sent.generation
        if self._reject(sent):
            keys = (_LOGIN, sent.credential.username) if current else (sent.credential.username,)
            with self._write(*keys, notification=True):
                return OperationResult(True, await self.save())
        # 已移除成员可完成已发尝试，但失效通知仍须撤销该槽的其他在途请求，不恢复或覆盖任何成员。
        source = sent.source
        if source is not None and (source in self._temporary or source in self._removed):
            if source.generation is sent.generation and source.credential.cookies == sent.credential.cookies:
                source.adopt(replace(source.credential, status=CredentialStatus.INVALID))
                self._temporary.discard(source)
                self._removed.discard(source)
                return OperationResult(True)
        return OperationResult(False)

    def view(self, ref: AccountRef, *, warnings: tuple[Notice, ...] = ()) -> AccountView:
        return account_view(self.snapshot(ref), warnings=warnings)

    def cached(self) -> AuthResult:
        """快速认证仅认可与当前登录同源、同凭证的活跃池记录。"""
        self._check_open()
        current = self._current
        if current is None or current not in self._members or current.credential.status is not CredentialStatus.ACTIVE:
            raise BusinessError(21)
        if not _stable_name(current.credential.username) or not current.credential.cookies:
            raise BusinessError(21)
        return AuthResult(self._reference(current, Verification.CACHED), Verification.CACHED, account_view(current.credential))

    def _member_index(self, account: _Account, username: str) -> int:
        same_name = len(self._members)
        for index, member in enumerate(self._members):
            if member is account:
                return index
            if member.credential.username == username:
                same_name = index
        return same_name

    def _save_login(self, account: _Account, verified: CredentialSnapshot, *, explicit: bool = False) -> None:
        # 登录自动保存是唯一可按稳定用户名同步另一来源的场合；仍保留原备注及优先级。
        if verified.username is not None:
            index = self._member_index(account, verified.username)
            if index == len(self._members):
                verified = replace(verified, order=1)
                self._members.append(account)
            else:
                member = self._members[index]
                previous = member.credential
                if member is not account and previous.cookies == verified.cookies:
                    member.merged_into = account
                verified = replace(verified, note=previous.note, order=previous.order)
                self._members[index] = account
            self._config.stage_member(index, verified)
        account.adopt(verified, login=explicit, verified=True)
        self._current = account
        self._config.stage_login(verified)

    async def _verify(self, sent: CredentialSnapshot, gateway: "KmoeGateway") -> tuple[CredentialSnapshot, tuple[Notice, ...]]:
        self._refreshes.check_running()
        if not sent.cookies:
            raise BusinessError(21)
        profile = await _account_request(gateway.account_for(credential=sent))
        self._refreshes.check_running()
        # 只投影协议明确给出的诊断。单纯余额未知不等于解析失败，非 VIP 不要求 VIP 额度。
        warnings = ()
        diagnostic = getattr(profile, "diagnostic", None)
        if diagnostic == "PROFILE_USER_TOTAL_MISSING":
            warnings = (Notice.PROFILE_USER_TOTAL_MISSING,)
        elif diagnostic == "PROFILE_QUOTA_INCOMPLETE":
            warnings = (Notice.INCOMPLETE_METADATA,)
        return sent.verified(profile), warnings

    async def authenticate(self, request: AuthRequest, gateway: "KmoeGateway") -> AuthResult:
        """一次显式登录或当前 Cookie 验证。网关由本次操作提供，不触发隐式选站。"""
        self._refreshes.check_running()
        if request.username is None:
            return await self._authenticate(request, gateway)
        # 不共享口令操作，但引擎关闭时同样必须取消并等待真实请求和保存结束。
        management = self._write(_LOGIN, request.username) if request.auto_save else nullcontext()
        with management, self._observe(_stable_name(request.username) or object()) as observed:
            result = await self._refreshes.private(lambda: self._authenticate(request, gateway, observed))
            self._refreshes.check_running()
            self._resolve(result.account)
            return result

    async def _authenticate(self, request: AuthRequest, gateway: "KmoeGateway", observed: Optional[_Observation] = None) -> AuthResult:
        account = self._current
        verification = Verification.ONLINE
        grant = None
        if request.username is None:
            current = await self.current_for_update()
            result = await self._refresh(self._resolve(current), gateway, auth=request)
            account = self._current
            if Notice.DEGRADED in result.warnings:
                verification = Verification.DEGRADED
            grant = result.grant
            warnings = result.warnings
        else:
            # 口令登录是独立的授权操作，不能因同名就共享登录或借用已保存的身份。
            if request.password is None:
                raise BusinessError(43)
            username = _stable_name(request.username)
            cookies = await _account_request(gateway.login_checked(request.username, request.password))
            sent = CredentialSnapshot(cookies, username)
            self._destination(sent, observed)
            verified, warnings = await self._verify(sent, gateway)
            # 请求期间新签出的临时身份也可能已撤销，响应轮换 Cookie 不能绕开原身份复核。
            existing = self._destination(sent, observed)
            destination = self._destination(verified, observed)
            if request.auto_save:
                account = destination or existing or _Account(verified)
                if account.temporary:
                    account.temporary = False
                    self._temporary.discard(account)
                self._save_login(account, verified, explicit=True)
                generation = account.generation
                warnings += await self.save()
                self._check_generation(account, generation)
            else:
                grant = self._readonly(verified, destination, observed.domain)
        self._refreshes.check_running()
        if grant is not None:
            self._check_generation(grant.account, grant.generation)
            ref = self._issue(grant)
        else:
            ref = self._reference(account, verification)
        return AuthResult(ref, verification, self.view(ref), warnings)

    def _share_verified(self, account: _Account, verified: CredentialSnapshot) -> CredentialSnapshot:
        """原先分离的登录和池记录，仅在稳定用户名和更新后凭证都相同时共享本次验证结果。"""
        current = self._current
        if current is None or current in self._members or not _stable_name(verified.username) or not verified.cookies:
            return verified
        match = self._matching(verified)
        if match is None or match is account:
            return verified
        # 保留实际发起验证的槽。另一来源只提供成员属性，不带回其旧资料或余额。
        match.merged_into = account
        if account is current:
            self._members[self._members.index(match)] = account
            return replace(verified, note=match.credential.note, order=match.credential.order)
        if match is current:
            self._current = account
        return verified

    def _check_generation(self, account: _Account, generation: object) -> None:
        self._refreshes.check_running()
        if account.generation is generation and (account.temporary or self._selected(account)):
            return
        if (account.temporary or self._selected(account)) and account.credential.status is CredentialStatus.INVALID:
            raise BusinessError(21)
        error = BusinessError(10)
        error.hint = "账号凭证已变化，请重新验证"
        raise error

    async def _execute(self, account: _Account, sent: CredentialUse, gateway: "KmoeGateway", requirement: Requirement) -> Refreshed:
        """只有共享任务的执行者访问网关、合并结果并完成本次保存。"""
        self._check_generation(account, sent.generation)
        with self._observe(account.domain) as observed:
            return await self._verify_and_save(account, sent, gateway, requirement, observed)

    async def _verify_and_save(
        self, account: _Account, sent: CredentialUse, gateway: "KmoeGateway", requirement: Requirement, observed: _Observation
    ) -> Refreshed:
        try:
            verified, warnings = await self._verify(sent.credential, gateway)
        except BusinessError as error:
            failure = error.info
            transient = error.code == 53
            if requirement.for_download and error.code == 51:
                from .._site.gateway import _TransientCommunicationError

                transient = isinstance(error, _TransientCommunicationError)
        else:
            failure = None
        self._check_generation(account, sent.generation)
        if failure:
            usable = account.credential.status in (CredentialStatus.ACTIVE, CredentialStatus.QUOTA_EXCEEDED)
            if transient and requirement.for_download and account is self._current and usable:
                return Refreshed(account.credential.degraded(), sent.generation, (Notice.DEGRADED,))
            changed = failure.code == 21 and self._reject(sent)
            generation = account.generation
            warnings = await self.save() if changed else ()
            return Refreshed(account.credential, generation, warnings, failure)

        destination = account if verified.cookies == sent.credential.cookies else self._destination(verified, observed)
        if requirement.scope is Scope.TEMPORARY:
            return Refreshed(verified, sent.generation, warnings, grant=self._readonly(verified, destination, observed.domain))
        if destination is not None and destination.temporary:
            # 持久来源随后取得该凭证，先结束只读的旧授权，避免它与新代次分离。
            destination.generation = object()
            destination.merged_into = account
            self._temporary.discard(destination)
        if requirement.scope is Scope.LOGIN:
            if account is not self._current:
                raise BusinessError(21)
            self._save_login(account, verified)
        else:
            current = account.credential
            verified = replace(verified, note=current.note, order=current.order)
            verified = self._share_verified(account, verified)
            account.adopt(verified, verified=True)
            if account in self._members:
                self._config.stage_member(self._members.index(account), verified)
            if account is self._current:
                self._config.stage_login(verified)
        return Refreshed(account.credential, account.generation, warnings + await self.save(), source_generation=sent.generation)

    async def _refresh(
        self,
        account: _Account,
        gateway: "KmoeGateway",
        *,
        member: bool = False,
        auth: Optional[AuthRequest] = None,
        needed: Optional[Callable[[CredentialSnapshot], bool]] = None,
        abort_batch: Optional[asyncio.Event] = None,
    ) -> Refreshed:
        while True:
            self._refreshes.check_running()
            affected = self._affected(account)
            blocker = self._blocker(affected)
            if blocker is not None:
                await blocker.wait()
                if not member:
                    account = self._resolve(await self.current_for_update())
                continue
            selected = account in self._members if member else account is self._current
            if not selected or (not member and account.credential.status is CredentialStatus.INVALID):
                raise BusinessError(21)
            sent = CredentialUse(account.credential, account.generation)
            if needed is not None and not needed(account.credential):
                return Refreshed(sent.credential, sent.generation)
            scope = Scope.IF_NEEDED if needed is not None else Scope.ONLINE
            if auth is not None:
                if not auth.auto_save:
                    scope = Scope.TEMPORARY
                elif account.credential.username and account not in self._members:
                    scope = Scope.LOGIN
            requirement = Requirement(scope, for_download=bool(auth and auth.for_download and auth.password is None))
            result = await self._refreshes.run(
                sent.generation,
                gateway,
                requirement,
                lambda source=account, used=sent, spec=requirement: self._execute(source, used, gateway, spec),
                abort_batch,
                affected,
            )
            if result is not None:
                self._check_generation(account, result.generation)
                if not member and account is not self._current:
                    raise BusinessError(21)
                if result.failure and not member:
                    raise BusinessError(result.failure.code, diagnostic=result.failure.diagnostic)
                return result

    async def status(self, ref: AccountRef, gateway: "KmoeGateway") -> AccountView:
        result = await self._refresh(self._resolve(ref), gateway)
        return account_view(result.credential, warnings=result.warnings)

    async def refresh_member(
        self,
        ref: AccountRef,
        gateway: "KmoeGateway",
        *,
        needed: Optional[Callable[[CredentialSnapshot], bool]],
        abort_batch: asyncio.Event,
        preferred: Optional[AccountRef] = None,
        rebound: Optional[list[AccountRef]] = None,
    ) -> tuple[Notice, ...]:
        try:
            account = self._resolve(ref)
            result = await self._refresh(account, gateway, member=True, needed=needed, abort_batch=abort_batch)
        except BusinessError as error:
            if error.code == 10:
                return ()  # 已有更新身份；旧请求的失败不属于新成员。
            if error.code == 21:
                return (Notice.REFRESH_FAILED,)
            raise
        if result.failure:
            if result.failure.code not in (21, 22, 44, 51, 53):
                raise BusinessError(result.failure.code, diagnostic=result.failure.diagnostic)
            return (Notice.REFRESH_FAILED, *result.warnings)
        if (
            preferred is not None
            and rebound is not None
            and result.source_generation is not None
            and result.generation is not result.source_generation
        ):
            link = self._refs[preferred]
            if link.account is account and link.generation is result.source_generation and link.verification is not Verification.DEGRADED:
                # 只有本次预览亲自等待的同一代在线刷新可以交接授权；旧引用本身仍失效。
                rebound.append(self._reference(account, Verification.ONLINE))
        return result.warnings

    async def save(self) -> tuple[Notice, ...]:
        self._check_open()
        return await self._config.save()

    def _find(self, username: str) -> Optional[_Account]:
        self._check_open()
        return next((member for member in self._members if member.credential.username == username), None)

    def can_add(self, request: AddAccountRequest) -> bool:
        if type(request.username) is not str or not _stable_name(request.username):
            raise BusinessError(41)
        self._check_write(frozenset((request.username,)))
        if self._find(request.username):
            return False
        if request.password is None:
            raise BusinessError(43)
        if type(request.order) is not int or (request.note is not None and type(request.note) is not str):
            raise BusinessError(41)
        return True

    async def add(self, request: AddAccountRequest, gateway: "KmoeGateway") -> OperationResult:
        if not self.can_add(request):
            return OperationResult(False)
        with self._write(request.username):
            login = AuthRequest(request.username, request.password, auto_save=False, connection=request.connection)
            verified = await self.authenticate(login, gateway)
            value = replace(self.snapshot(verified.account), note=request.note, order=request.order)
            account = self._resolve(verified.account)
            account.temporary = False
            self._temporary.discard(account)
            account.adopt(value, login=True)
            self._config.stage_member(len(self._members), value)
            self._members.append(account)
            return OperationResult(True, verified.warnings + await self.save())

    async def update(self, request: UpdateAccountRequest) -> OperationResult:
        with self._write(request.username):
            return await self._update(request)

    async def _update(self, request: UpdateAccountRequest) -> OperationResult:
        account = self._find(request.username)
        if not account:
            return OperationResult(False)
        previous = account.credential
        if request.order is not None and type(request.order) is not int:
            raise BusinessError(41)
        if request.note is not None and type(request.note) is not str:
            raise BusinessError(41)
        updated = replace(
            previous,
            note=request.note if request.note is not None else previous.note,
            order=request.order if request.order is not None else previous.order,
        )
        if updated == previous:
            return OperationResult(False)
        account.credential = updated
        self._config.stage_member(self._members.index(account), updated)
        return OperationResult(True, await self.save())

    async def use(self, username: str) -> OperationResult:
        with self._write(_LOGIN, username):
            account = self._find(username)
            if not account or self._current is account:
                return OperationResult(False)
            self._current = account
            self._config.stage_login(account.credential)
            return OperationResult(True, await self.save())

    async def reset(self) -> OperationResult:
        with self._write():
            self._current = None
            self._members.clear()
            return await self._config.reset()

    async def clear_login(self) -> OperationResult:
        with self._write(_LOGIN):
            if self._current is None and not self._config.has_login_fields:
                return OperationResult(False)
            self._current = None
            self._config.stage_login(None)
            return OperationResult(True, await self._config.save())

    async def remove(self, username: str) -> OperationResult:
        with self._write(username):
            return await self._remove(username)

    async def _remove(self, username: str) -> OperationResult:
        for index, account in enumerate(self._members):
            if account.credential.username == username:
                del self._members[index]
                self._removed.add(account)
                if account is self._current:
                    account.credential = replace(account.credential, order=None, note=None)
                    if account.credential.status is CredentialStatus.INVALID:
                        self._config.stage_login(None)
                self._config.stage_member(index, None)
                return OperationResult(True, await self._config.save())
        return OperationResult(False)

    def stop(self) -> None:
        """由作用域同步停止接收刷新；已取得的存储也不能再发起请求。"""
        self._refreshes.stop()

    async def close_refreshes(self) -> None:
        """在关闭任何网关或会话之前，等待已开始的刷新及其保存真正收尾。"""
        await self._refreshes.close()
        if self._writes:
            await asyncio.gather(*(done.wait() for done in self._writes))

    async def aclose(self) -> None:
        await self.close_refreshes()
        self._closed = True
        self._refs.clear()
        self._temporary.clear()
        self._removed.clear()
        self._members.clear()
        self._current = None
