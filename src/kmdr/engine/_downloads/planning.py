"""按原书卷序规划，执行权和生效参数只留在签发计划的引擎内。"""

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import astuple, dataclass, field, replace
from typing import TYPE_CHECKING, Optional
from weakref import ReferenceType, ref

from kmdr.kmoe.models import VolInfo

from .._runtime.context import DownloadParameters
from ..contracts import Downloader
from ..errors import BusinessError, InvalidPlanError
from ..models import BookDetails, VolumeSelection
from ..requests import DownloadOptions
from ..views import (
    AccountRef,
    BatchResult,
    BatchSnapshot,
    DownloadPlan,
    DownloadPlanView,
    Notice,
    QuotaCheck,
    SubmissionResult,
    VolumeTaskSnapshot,
)

if TYPE_CHECKING:
    from .._transfer.root import RestrictedRoot

_FULL_WIDTH = str.maketrans('\\/:*?"<>|', "＼／：＊？＂＜＞｜")


def readable_safe_filename(name: str) -> str:
    return name.translate(_FULL_WIDTH).strip()


def format_filename(book_name: str, volume_name: str, extension: str) -> str:
    return readable_safe_filename(f"[Kmoe][{book_name}][{volume_name}].{extension}")


def _select(details: BookDetails, choice: VolumeSelection) -> tuple[VolInfo, ...]:
    if choice.ids is not None and not choice.ids.issubset(v.id for v in details.volumes):
        raise BusinessError(41, diagnostic="selection")
    matches = (
        v
        for v in details.volumes
        if (choice.ids is None or v.id in choice.ids)
        and (choice.vol_type is None or v.vol_type is choice.vol_type)
        and (choice.indices is None or v.index in choice.indices)
        and (choice.max_size is None or v.size <= choice.max_size)
    )
    return tuple(matches)[: choice.limit]


def _targets(name: str, selected: tuple[VolInfo, ...], options: DownloadOptions, root: Optional["RestrictedRoot"]):
    folder = readable_safe_filename(name)
    if not folder.rstrip(". ") or "\0" in folder or any("\0" in v.name for v in selected):
        raise BusinessError(41, diagnostic="dest")
    try:
        directory = os.path.join(options.dest, folder)
        if root is None:
            directory = os.path.abspath(directory)
        exists = os.path.exists if root is None else root.exists
        paths = tuple(os.path.join(directory, format_filename(name, v.name, options.format)) for v in selected)
        return directory, paths, tuple(exists(path) for path in paths)
    except (OSError, ValueError):
        pass
    raise BusinessError(41, diagnostic="dest")


class _TargetScans:
    """受限规划的在途检查由引擎收回，不在可能反复取消的请求内等待线程。"""

    def __init__(self):
        self._pending: set[asyncio.Future] = set()

    @classmethod
    async def open(cls) -> "_TargetScans":
        return cls()

    async def inspect(self, name: str, selected: tuple[VolInfo, ...], options: DownloadOptions, root: "RestrictedRoot"):
        scan = asyncio.get_running_loop().run_in_executor(None, _targets, name, selected, options, root)
        self._pending.add(scan)
        scan.add_done_callback(self._finished)
        return await asyncio.shield(scan)

    def _finished(self, scan: asyncio.Future) -> None:
        self._pending.discard(scan)
        if not scan.cancelled():
            scan.exception()  # 调用方可能已经断连。

    async def aclose(self) -> None:
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)


@dataclass(frozen=True, repr=False)
class PlanBinding:
    view: DownloadPlanView
    account: AccountRef
    implementation: type[Downloader]
    options: DownloadOptions
    parameters: DownloadParameters
    targets: tuple[str, ...]
    plan: ReferenceType[DownloadPlan]
    _issued: tuple = field(init=False)

    def __post_init__(self):
        # 视图及书卷对象是共享的。独立保留签发时的字段值，防止绕过 frozen 修改嵌套内容。
        object.__setattr__(self, "_issued", astuple(self.view))

    def is_current(self) -> bool:
        try:
            return getattr(self.plan(), "view", None) is self.view and astuple(self.view) == self._issued
        except (AttributeError, TypeError, ValueError, RecursionError):
            return False


class PlannedDownloader(Downloader):
    """各策略共用规划与批次入口，具体类仅负责单卷执行。"""

    strategy: str
    use_pool: bool = False

    async def plan(self, account: AccountRef, details: BookDetails, selection: VolumeSelection, options: DownloadOptions) -> DownloadPlan:
        context = self._context
        root = context.restricted_root()
        if root is not None:
            if options.dest is not None:
                raise BusinessError(41, diagnostic="dest")
            # 只用启动时固定的绝对目录，不能让配置合并或当前工作目录重选位置。
            options = replace(options, dest=root.path)
        selected = _select(details, selection)
        reset_ratio = self.use_pool and (type(options.per_cred_ratio) not in (int, float) or not 0 < options.per_cred_ratio <= 1)
        if reset_ratio:
            options = replace(options, per_cred_ratio=1.0)
        accounts = await context.accounts()
        accounts.capture(account)
        config = await context.config()
        parameters = await context.download_parameters(options)
        effective = config.effective_download(options, retry=parameters.retry)
        if root is None:
            directory, targets, exists = await asyncio.to_thread(_targets, details.book.name, selected, effective, root)
        else:
            scans = await context._resource(_TargetScans, _TargetScans.open)
            directory, targets, exists = await scans.inspect(details.book.name, selected, effective, root)
        context._check_running()
        pending = tuple(v for v, present in zip(selected, exists) if not present)
        skipped = tuple(v for v, present in zip(selected, exists) if present)
        warnings = ()
        if self.use_pool and selected:
            pool = await context.pool()
            available, warnings, account = await pool.preview_for_plan(
                account, context, effective.connection, parameters.num_workers, effective.per_cred_ratio
            )
        else:
            available = accounts.view(account).available_mb
        context._check_running()
        accounts.capture(account)
        if reset_ratio:
            warnings = (*warnings, Notice.RATIO_RESET)
        check = QuotaCheck(sum(v.size for v in selected), available)
        if check.insufficient:
            warnings = (*warnings, Notice.INSUFFICIENT)
        view = DownloadPlanView(
            book=details.book,
            selected=selected,
            target_path=directory,
            format=effective.format,
            strategy=self.strategy,
            use_pool=self.use_pool,
            pending=pending,
            skipped=skipped,
            estimate_mb=sum(v.size for v in pending),
            check=check,
            warnings=warnings,
        )
        plan = DownloadPlan(view)
        context.plans[plan] = PlanBinding(view, account, type(self), effective, parameters, targets, ref(plan))
        return plan

    async def submit(self, plan: DownloadPlan) -> SubmissionResult:
        self._context._check_running()
        binding = self._context.plans.get(plan) if type(plan) is DownloadPlan else None
        if binding is None or not binding.is_current():
            raise InvalidPlanError()
        return await self._context.downloads().submit(binding)

    def get_batch(self, batch_id: str) -> BatchSnapshot:
        return self._context.downloads().get_batch(batch_id)

    def get_task(self, task_id: str) -> VolumeTaskSnapshot:
        return self._context.downloads().get_task(task_id)

    def watch(self, batch_id: str, *, min_interval: float = 0.25) -> AsyncIterator[BatchSnapshot]:
        return self._context.downloads().watch(batch_id, min_interval=min_interval)

    async def wait(self, batch_id: str) -> BatchResult:
        return await self._context.downloads().wait(batch_id)

    async def cancel_batch(self, batch_id: str) -> BatchSnapshot:
        return await self._context.downloads().cancel_batch(batch_id)
