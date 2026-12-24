"""单事件循环内的批次进度。执行器提交结果，读者只取最新快照。"""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from enum import Enum
from typing import Optional

from kmdr.kmoe.models import VolInfo

from ._execution import ProgressReporter
from .views import BatchResult, BatchSnapshot, BatchState, BatchSummary, VolumeResult, VolumeState, VolumeTaskSnapshot


class Phase(Enum):
    WAITING = "waiting"
    DOWNLOADING = "downloading"
    RETRYING = "retrying"
    MERGING = "merging"
    FALLBACK = "fallback"
    PUBLISHING = "publishing"


class BatchProgress:
    def __init__(self, batch_id: str, tasks: Mapping[str, VolInfo], skipped: tuple[VolumeResult, ...] = ()):
        self._id = batch_id
        self._tasks = {key: VolumeTaskSnapshot(key, batch_id, vol, VolumeState.QUEUED, Phase.WAITING.value) for key, vol in tasks.items()}
        self._skipped = tuple(skipped)
        self._state = BatchState.QUEUED
        self._result: Optional[BatchResult] = None
        self._changed = asyncio.Event()

    def _notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def get_task(self, task_id: str) -> VolumeTaskSnapshot:
        return self._tasks[task_id]

    def reporter(self, task_id: str) -> ProgressReporter:
        self.get_task(task_id)

        def report(phase: str, completed_bytes: int, total_bytes: Optional[int]) -> None:
            task = self.get_task(task_id)
            if task.result is not None:
                return
            try:
                safe_phase = Phase(phase).value
            except ValueError:
                safe_phase = task.phase
            updated = replace(task, phase=safe_phase, state=VolumeState.RUNNING, completed_bytes=completed_bytes, total_bytes=total_bytes)
            if updated != task:
                self._tasks[task_id] = updated
                self._state = BatchState.RUNNING
                self._notify()

        return report

    def settle(self, result: VolumeResult) -> None:
        if result.task_id is None or result.state in (VolumeState.QUEUED, VolumeState.RUNNING):
            raise ValueError("需要带任务标识的卷终态")
        task = self.get_task(result.task_id)
        if task.volume != result.volume:
            raise ValueError("卷与任务不匹配")
        if task.result is None:
            self._tasks[result.task_id] = replace(task, result=result, state=result.state, phase=result.state.value)
            self._state = BatchState.RUNNING
            self._notify()

    def snapshot(self) -> BatchSnapshot:
        counts = Counter(t.state for t in self._tasks.values())
        summary = BatchSummary(
            len(self._tasks) + len(self._skipped),
            counts[VolumeState.COMPLETED],
            len(self._skipped) + counts[VolumeState.SKIPPED],
            counts[VolumeState.FAILED],
            counts[VolumeState.CANCELLED],
        )
        return BatchSnapshot(self._id, self._state, summary, tuple(self._tasks.values()), self._skipped, self._result)

    def finish(self, state: BatchState) -> BatchResult:
        """由执行器明确结束批次，不从阶段、字节数或读者行为推断。"""
        if self._result is None:
            results = tuple(t.result for t in self._tasks.values() if t.result is not None)
            if len(results) != len(self._tasks) or state not in (BatchState.SUCCEEDED, BatchState.CANCELLED, BatchState.FAILED):
                raise ValueError("批次尚未结束")
            self._state = state
            self._result = BatchResult(self._id, state, results + self._skipped, self.snapshot().summary)
            self._notify()
        return self._result

    async def subscribe(self) -> AsyncIterator[BatchSnapshot]:
        """不排队历史事件；每个读者单独持有其上次快照对应的变化信号。"""
        while True:
            changed = self._changed
            current = self.snapshot()
            yield current
            if current.result is not None:
                return
            await changed.wait()
