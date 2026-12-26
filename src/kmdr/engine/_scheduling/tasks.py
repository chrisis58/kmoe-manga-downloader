"""引擎内共享调度：线程只检查文件，接收、撤出和结算均在事件循环内同步完成。"""

import asyncio
import os
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from contextvars import Context
from dataclasses import astuple, dataclass, fields, replace
from functools import partial
from itertools import count
from typing import TYPE_CHECKING, Optional
from uuid import uuid4

from kmdr.kmoe.models import VolInfo

from .._runtime.context import EngineContext
from .._runtime.engine import _join_close
from ..errors import BusinessError, CapacityError, CapacityReason, InvalidPlanError, PathConflictError, RecordUnavailableError, _failure_info
from ..views import BatchResult, BatchSnapshot, SkipReason, SubmissionResult, VolumeResult, VolumeState, VolumeTaskSnapshot
from .execution import ExecutionContext, VolumeTask
from .progress import BatchProgress

if TYPE_CHECKING:
    from .._downloads.planning import PlanBinding
    from .._transfer.root import RestrictedRoot

DEFAULT_QUEUE_SIZE = 1024
DEFAULT_HISTORY_LIMIT = 128


def _inspect(targets: tuple[str, ...], *, root: Optional["RestrictedRoot"] = None) -> tuple[tuple[str, bool], ...]:
    if root is None:
        return tuple((os.path.normcase(os.path.realpath(path)), os.path.exists(path)) for path in targets)
    # 根已固定，子路径不允许别名；realpath 本身会沿链接访问尚未授权的位置。
    try:
        return tuple((os.path.normcase(path), root.exists(path)) for path in targets)
    except (OSError, ValueError):
        pass
    raise BusinessError(41, diagnostic="dest")


def _spawn(coro) -> asyncio.Task:
    """不把提交方的隐式身份或其他请求状态带入常驻消费者。"""
    try:
        return Context().run(asyncio.create_task, coro)
    except BaseException:
        coro.close()
        raise


def _unchanged(model, issued: tuple) -> bool:
    for field, expected in zip(fields(model), issued):
        value = getattr(model, field.name, None)
        if type(value) is not type(expected) or value != expected:
            return False
    return True


@dataclass
class _Job:
    task: VolumeTask
    path: str
    content: tuple[str, str, str]
    book_fields: tuple
    volume_fields: tuple
    runner: Optional[asyncio.Task] = None
    cancelled_by_failure: bool = False

    def validate(self) -> None:
        if not _unchanged(self.task.book, self.book_fields) or not _unchanged(self.task.volume, self.volume_fields):
            raise InvalidPlanError()

    def result_volume(self, progress: BatchProgress) -> VolInfo:
        # 正常路径复用详情对象。绕过 frozen 改写卷时，只为异常项还原接收时的安全字段。
        if _unchanged(self.task.volume, self.volume_fields):
            return self.task.volume
        volume = VolInfo(*self.volume_fields)
        progress.restore_volume(self.task.task_id, volume)
        return volume


@dataclass
class _Batch:
    progress: BatchProgress
    jobs: dict[str, _Job]  # 仅含尚未收尾的自有任务，不持有其他批次的引用。


class _Pool:
    def __init__(self, size: int):
        self.ready = asyncio.Event()
        self.slots = asyncio.Semaphore(size)
        # 按插入顺序调度，允许取消和发布回滚直接按标识撤出，不占用等待容量。
        self.waiting: OrderedDict[str, _Job] = OrderedDict()


class DownloadTaskManager:
    def __init__(self, context: EngineContext):
        self._context = context
        self._prefix = uuid4().hex
        self._serial = count(1)
        self._closed = False
        self._pool: Optional[_Pool] = None
        self._workers: set[asyncio.Task] = set()
        self._records: dict[str, _Batch] = {}
        self._history: deque[str] = deque()
        self._history_limit = DEFAULT_HISTORY_LIMIT
        self._targets: dict[str, _Job] = {}
        self._preparing: dict[asyncio.Future, set[str]] = {}

    def _check_running(self) -> None:
        self._context._check_running()
        if self._closed:
            raise BusinessError(11)

    async def submit(self, binding: "PlanBinding") -> SubmissionResult:
        self._check_running()
        root = self._context.restricted_root()
        if not binding.view.selected:
            return SubmissionResult(None, binding.view.warnings)

        # 初查尚未返回时，原占用者可能已发布并释放目标。只为当前准备保留变化，
        # 若检查结果可能失效则重查；复核、容量检查、发布之间没有挂起点。
        done = asyncio.get_running_loop().create_future()
        changed: set[str] = set()
        inspect = _inspect if root is None else partial(_inspect, root=root)
        self._preparing[done] = changed
        try:
            while True:
                changed.clear()
                scan = _spawn(asyncio.to_thread(inspect, binding.targets))
                await _join_close(scan)
                self._check_running()
                paths = scan.result()
                if changed.isdisjoint(path for path, _ in paths):
                    return self._admit(binding, paths)
        except BusinessError:
            raise
        except Exception:
            pass  # 不把文件名、线程或任务工厂的异常链交给前端。
        finally:
            del self._preparing[done]
            done.set_result(None)
        raise BusinessError(11)

    def _admit(self, binding: "PlanBinding", paths: tuple[tuple[str, bool], ...]) -> SubmissionResult:
        if not binding.is_current():
            raise InvalidPlanError()
        view = binding.view
        limits = binding.parameters
        batch_id = f"{self._prefix}-{next(self._serial)}"
        book_fields = astuple(view.book)
        jobs = {}
        skipped = []
        planned = {}
        for index, (volume, target, (path, exists)) in enumerate(zip(view.selected, binding.targets, paths)):
            content = view.book.id, volume.id, view.format
            previous = planned.get(path)
            if previous is not None and previous[0] != content:
                raise PathConflictError()
            original = previous[1] if previous is not None else self._targets.get(path)
            if original is not None:
                if original.content != content:
                    raise PathConflictError()
                skipped.append(
                    VolumeResult(
                        volume,
                        VolumeState.SKIPPED,
                        skip_reason=SkipReason.DUPLICATE,
                        original_task_id=original.task.task_id,
                        original_batch_id=original.task.batch_id,
                        filename=os.path.basename(target),
                    )
                )
            elif exists:
                skipped.append(VolumeResult(volume, VolumeState.SKIPPED, skip_reason=SkipReason.EXISTS, filename=os.path.basename(target)))
            else:
                task_id = f"{batch_id}/{index}"
                task = VolumeTask(task_id, batch_id, view.book, volume, target, binding.account, binding.options, binding.implementation)
                original = jobs[task_id] = _Job(task, path, content, book_fields, astuple(volume))
            planned[path] = content, original

        capacity = limits.queue_size or DEFAULT_QUEUE_SIZE
        available = capacity - (len(self._pool.waiting) if self._pool else 0)
        if len(jobs) > available:
            reason = CapacityReason.BATCH_TOO_LARGE if len(jobs) > capacity else CapacityReason.TEMPORARILY_FULL
            raise CapacityError(reason, required=len(jobs), available=available)

        progress = BatchProgress(
            batch_id,
            {key: job.task.volume for key, job in jobs.items()},
            tuple(skipped),
            filenames={key: os.path.basename(job.task.target_path) for key, job in jobs.items()},
        )
        self._history_limit = limits.history_limit or DEFAULT_HISTORY_LIMIT
        batch = _Batch(progress, jobs)
        if jobs:
            receipt = SubmissionResult(progress.snapshot(), view.warnings)
            self._publish(batch_id, batch, limits.num_workers)
            return receipt
        self._records[batch_id] = batch
        self._finish(batch_id, batch)
        return SubmissionResult(progress.snapshot(), view.warnings)

    def _publish(self, batch_id: str, batch: _Batch, size: int) -> None:
        pool = self._pool or _Pool(size)
        started = []
        try:
            if self._pool is None:
                for _ in range(size):
                    worker = _spawn(self._consume(pool))
                    started.append(worker)
                    self._workers.add(worker)
                    worker.add_done_callback(self._workers.discard)
            self._check_running()
            self._records[batch_id] = batch
            for key, job in batch.jobs.items():
                self._targets[job.path] = job
                pool.waiting[key] = job
            pool.ready.set()
            self._pool = pool
        except BaseException:
            for worker in started:
                worker.cancel()
            self._records.pop(batch_id, None)
            for key, job in batch.jobs.items():
                self._targets.pop(job.path, None)
                pool.waiting.pop(key, None)
            raise

    async def _consume(self, pool: _Pool) -> None:
        while not self._closed:
            if not pool.waiting:
                pool.ready.clear()
                await pool.ready.wait()
                continue
            await self._execute(pool.waiting.popitem(last=False)[1], pool.slots)

    async def _run(self, job: _Job, context: ExecutionContext) -> VolumeResult:
        task = job.task
        root = self._context.restricted_root()
        if root is None:
            exists = await asyncio.to_thread(os.path.exists, task.target_path)
        else:
            from .._transfer.files import target_exists

            exists = await target_exists(task.target_path, root)
        job.validate()
        if exists:
            return VolumeResult(task.volume, VolumeState.SKIPPED, task.task_id, skip_reason=SkipReason.EXISTS)
        downloader = self._context.get(task.implementation)
        result = await downloader._download_volume(task, context)
        if (
            type(result) is not VolumeResult
            or result.task_id != task.task_id
            or result.volume != task.volume
            or result.state not in (VolumeState.COMPLETED, VolumeState.SKIPPED)
        ):
            raise BusinessError(50)
        return result

    async def _execute(self, job: _Job, slots: asyncio.Semaphore) -> None:
        task = job.task
        batch = self._records[task.batch_id]
        try:
            job.validate()
            batch.progress.start(task.task_id)
            context = ExecutionContext(
                task.account,
                slots,
                batch.progress.reporter(task.task_id),
                lambda: None,
                warn=partial(batch.progress.warn, task.task_id),
                feedback=partial(batch.progress.feedback, task.task_id),
            )
            job.runner = _spawn(self._run(job, context))
            result = await job.runner
        except asyncio.CancelledError:
            volume = job.result_volume(batch.progress)
            result = VolumeResult(volume, VolumeState.CANCELLED, task.task_id, cancelled_by_failure=job.cancelled_by_failure)
        except Exception as exc:
            result = VolumeResult(job.result_volume(batch.progress), VolumeState.FAILED, task.task_id, error=_failure_info(exc))
        else:
            volume = job.result_volume(batch.progress)
            if volume is not result.volume:
                result = replace(result, volume=volume)

        self._settle(batch, job, result)
        if result.state is VolumeState.FAILED and batch.jobs:
            self._cancel(batch, by_failure=True)

    def _settle(self, batch: _Batch, job: _Job, result: VolumeResult) -> None:
        job.runner = None  # 失败协程的诊断栈可能还引用本次任务。
        batch.progress.settle(result)
        del batch.jobs[job.task.task_id]
        del self._targets[job.path]
        if result.state is VolumeState.COMPLETED:
            for changed in self._preparing.values():
                changed.add(job.path)
        if not batch.jobs:
            self._finish(job.task.batch_id, batch)

    def _finish(self, batch_id: str, batch: _Batch) -> None:
        batch.progress.finish()
        self._history.append(batch_id)
        if len(self._history) > self._history_limit:
            del self._records[self._history.popleft()]

    def _cancel(self, batch: _Batch, *, by_failure: bool = False) -> None:
        if not batch.progress.stop():
            return
        for job in tuple(batch.jobs.values()):
            if job.runner is None:
                task = job.task
                del self._pool.waiting[task.task_id]
                volume = job.result_volume(batch.progress)
                self._settle(batch, job, VolumeResult(volume, VolumeState.CANCELLED, task.task_id, cancelled_by_failure=by_failure))
            else:
                job.cancelled_by_failure = by_failure
                job.runner.cancel()

    def _batch(self, batch_id: str) -> _Batch:
        self._check_running()
        if type(batch_id) is not str or batch_id not in self._records:
            raise RecordUnavailableError()
        return self._records[batch_id]

    def get_batch(self, batch_id: str) -> BatchSnapshot:
        return self._batch(batch_id).progress.snapshot()

    def get_task(self, task_id: str) -> VolumeTaskSnapshot:
        if type(task_id) is str:
            batch = self._batch(task_id.partition("/")[0])
            try:
                return batch.progress.get_task(task_id)
            except KeyError:
                pass
        raise RecordUnavailableError()

    async def watch(self, batch_id: str, *, min_interval: float = 0.25) -> AsyncIterator[BatchSnapshot]:
        progress = self._batch(batch_id).progress
        del self  # 暂停在 yield 时仅持有进度，不延长引擎及执行资源的寿命。
        reader = progress.subscribe(min_interval)
        try:
            async for snapshot in reader:
                yield snapshot
        finally:
            await reader.aclose()

    async def wait(self, batch_id: str) -> BatchResult:
        progress = self._batch(batch_id).progress
        return await progress.wait()

    async def cancel_batch(self, batch_id: str) -> BatchSnapshot:
        batch = self._batch(batch_id)
        self._cancel(batch)
        return batch.progress.snapshot()

    def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        for batch in tuple(self._records.values()):
            self._cancel(batch)
        if self._pool is not None:
            self._pool.ready.set()

    async def aclose(self) -> None:
        self.stop()
        if self._preparing or self._workers:
            await asyncio.gather(*self._preparing, *self._workers, return_exceptions=True)
        self._pool = None
        self._records.clear()
        self._history.clear()
