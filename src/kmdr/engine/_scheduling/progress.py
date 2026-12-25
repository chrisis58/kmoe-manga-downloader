"""单事件循环内的批次进度。执行器提交结果，读者只取最新快照。"""

import asyncio
import sys
from collections import Counter
from collections.abc import AsyncIterator, Mapping
from copy import copy
from dataclasses import replace
from enum import Enum
from typing import Optional

from kmdr.kmoe.models import VolInfo

from ..errors import BusinessError
from ..views import _MAX_PARTS, BatchResult, BatchSnapshot, BatchState, BatchSummary, Notice, VolumeResult, VolumeState, VolumeTaskSnapshot
from .execution import ProgressReporter


class Phase(Enum):
    WAITING = "waiting"
    DOWNLOADING = "downloading"
    RETRYING = "retrying"
    MERGING = "merging"
    FALLBACK = "fallback"
    PUBLISHING = "publishing"


class BatchProgress:
    def __init__(
        self, batch_id: str, tasks: Mapping[str, VolInfo], skipped: tuple[VolumeResult, ...] = (), *, filenames: Optional[Mapping[str, str]] = None
    ):
        self._id = batch_id
        self._tasks = {
            key: VolumeTaskSnapshot(key, batch_id, vol, VolumeState.QUEUED, Phase.WAITING.value, filename=filenames[key] if filenames else None)
            for key, vol in tasks.items()
        }
        self._skipped = tuple(skipped)
        self._state = BatchState.QUEUED
        self._result: Optional[BatchResult] = None
        self._first_failure = None
        self._version = 0
        self._changed: Optional[asyncio.Event] = None
        self._finished = asyncio.Event()

    def _notify(self) -> None:
        self._version += 1
        if self._changed is not None:
            self._changed.set()
            self._changed = None

    def stop(self) -> bool:
        """只在首次转入收尾时请求取消，不能重复打断在途清理。"""
        if self._result is not None or self._state is BatchState.STOPPING:
            return False
        self._state = BatchState.STOPPING
        self._notify()
        return True

    def _update(self, task: VolumeTaskSnapshot) -> None:
        self._tasks[task.task_id] = task
        if self._state is BatchState.QUEUED:
            self._state = BatchState.RUNNING
        self._notify()

    def start(self, task_id: str) -> None:
        self._update(replace(self._tasks[task_id], state=VolumeState.RUNNING))

    def restore_volume(self, task_id: str, volume: VolInfo) -> None:
        self._tasks[task_id] = replace(self._tasks[task_id], volume=volume)

    def get_task(self, task_id: str) -> VolumeTaskSnapshot:
        # 公开任务壳与调度状态隔离，不深拷贝共享书卷，也不在进度上报路径做投影。
        task = self._tasks[task_id]
        return copy(task) if task.result is None else replace(task, result=copy(task.result))

    def reporter(self, task_id: str) -> ProgressReporter:
        if task_id not in self._tasks:
            raise KeyError(task_id)

        def report(phase: str, completed_bytes: int, total_bytes: Optional[int]) -> None:
            task = self._tasks[task_id]
            if task.result is not None:
                return
            try:
                safe_phase = Phase(phase).value
            except ValueError:
                safe_phase = task.phase
            updated = replace(task, phase=safe_phase, state=VolumeState.RUNNING, completed_bytes=completed_bytes, total_bytes=total_bytes)
            if updated != task:
                self._update(updated)

        return report

    def feedback(self, task_id: str, kind: str, value: int) -> None:
        """保留合并后仍可读取的事实，不记录事件队列或上游文本。"""
        task = self._tasks[task_id]
        if task.result is not None or type(kind) is not str or type(value) is not int:
            return
        if kind == "part" and 1 <= value <= _MAX_PARTS and value not in task.completed_parts:
            self._update(replace(task, completed_parts=(*task.completed_parts, value)))
        elif kind == "retry" and value >= 0:
            self._update(replace(task, retry_count=task.retry_count + 1, retries_left=value))
        elif kind == "fallback" and value == 0 and not task.fell_back:
            self._update(replace(task, fell_back=True))

    def warn(self, task_id: str, notice: Notice) -> None:
        task = self._tasks[task_id]
        if task.result is None and type(notice) is Notice and notice not in task.notices:
            self._update(replace(task, notices=(*task.notices, notice)))

    def settle(self, result: VolumeResult) -> None:
        if result.task_id is None or result.state in (VolumeState.QUEUED, VolumeState.RUNNING):
            raise ValueError("需要带任务标识的卷终态")
        task = self._tasks[result.task_id]
        if task.volume != result.volume:
            raise ValueError("卷与任务不匹配")
        if task.result is None:
            # 取消和失败也保留执行期警告，不能让告警覆盖卷终态或首因。
            warnings = tuple(dict.fromkeys((*result.warnings, *task.notices)))
            if result.filename != task.filename or warnings != result.warnings:
                result = replace(result, filename=task.filename, warnings=warnings)
            if result.state is VolumeState.FAILED and self._first_failure is None:
                self._first_failure = result.error
            self._update(replace(task, result=result, state=result.state, phase=result.state.value))

    def _summary(self) -> BatchSummary:
        counts = Counter(t.state for t in self._tasks.values())
        return BatchSummary(
            len(self._tasks) + len(self._skipped),
            counts[VolumeState.COMPLETED],
            len(self._skipped) + counts[VolumeState.SKIPPED],
            counts[VolumeState.FAILED],
            counts[VolumeState.CANCELLED],
        )

    def snapshot(self) -> BatchSnapshot:
        tasks = tuple(self.get_task(key) for key in self._tasks)
        skipped = tuple(copy(item) for item in self._skipped)
        return BatchSnapshot(self._id, self._state, self._summary(), tasks, skipped, self._result)

    def finish(self, state: Optional[BatchState] = None) -> BatchResult:
        """由执行器明确结束批次，不从阶段、字节数或读者行为推断。"""
        if self._result is None:
            results = tuple(t.result for t in self._tasks.values() if t.result is not None)
            summary = self._summary()
            if state is None:
                state = BatchState.FAILED if summary.failed else BatchState.CANCELLED if summary.cancelled else BatchState.SUCCEEDED
            if len(results) != len(self._tasks) or state not in (BatchState.SUCCEEDED, BatchState.CANCELLED, BatchState.FAILED):
                raise ValueError("批次尚未结束")
            self._state = state
            warnings = tuple(dict.fromkeys(warning for result in results for warning in result.warnings))
            self._result = BatchResult(self._id, state, results + self._skipped, summary, self._first_failure, warnings)
            self._finished.set()
            self._notify()
        return self._result

    async def wait(self) -> BatchResult:
        await self._finished.wait()
        return self._result

    async def subscribe(self, min_interval: float = 0) -> AsyncIterator[BatchSnapshot]:
        """只在等待读取时登记。无变化不计时，限频期间只需关注终态。"""
        if type(min_interval) not in (int, float) or not 0 <= min_interval <= sys.float_info.max:
            raise BusinessError(41, diagnostic="min_interval")
        loop = asyncio.get_running_loop()
        while True:
            version = self._version
            current = self.snapshot()
            deadline = loop.time() + min_interval
            yield current
            if current.result is not None:
                return
            if version == self._version:
                if self._changed is None:
                    self._changed = asyncio.Event()
                await self._changed.wait()
            remaining = deadline - loop.time()
            if self._result is None and remaining > 0:
                try:
                    await asyncio.wait_for(self._finished.wait(), remaining)
                except asyncio.TimeoutError:
                    pass
