"""下载回执和批次操作共用的快照模型与字段投影。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from kmdr.engine import BatchSnapshot, BatchState, BatchSummary, SkipReason, VolumeResult, VolumeState, VolumeTaskSnapshot

from ...protocol.results import ErrorData, Output, WarningData, project_error, project_warnings
from .books import VolumeData, volume_data


def summary_data(summary: BatchSummary) -> dict:
    return {
        "selected": summary.selected,
        "completed": summary.completed,
        "skipped": summary.skipped,
        "failed": summary.failed,
        "cancelled": summary.cancelled,
    }


def skipped_data(result: VolumeResult) -> dict:
    return {
        "volume": volume_data(result.volume),
        "skip_reason": result.skip_reason.value if result.skip_reason else None,
        "original_task_id": result.original_task_id,
        "original_batch_id": result.original_batch_id,
    }


def volume_result_data(result: VolumeResult) -> dict:
    return {
        **skipped_data(result),
        "state": result.state.value,
        "task_id": result.task_id,
        "filename": result.filename,
        "error": project_error(result.error) if result.error else None,
        "cancelled_by_failure": result.cancelled_by_failure,
        "warnings": project_warnings(result.warnings),
    }


def task_data(task: VolumeTaskSnapshot) -> dict:
    return {
        "task_id": task.task_id,
        "batch_id": task.batch_id,
        "volume": volume_data(task.volume),
        "state": task.state.value,
        "phase": task.phase,
        "completed_bytes": task.completed_bytes,
        "total_bytes": task.total_bytes,
        "filename": task.filename,
        "result": volume_result_data(task.result) if task.result else None,
    }


def batch_data(batch: BatchSnapshot) -> dict:
    result = batch.result
    return {
        "batch_id": batch.batch_id,
        "state": batch.state.value,
        "summary": summary_data(batch.summary),
        "skipped": [skipped_data(item) for item in batch.skipped],
        "tasks": [task_data(task) for task in batch.tasks],
        "result": None
        if result is None
        else {
            "first_failure": project_error(result.first_failure) if result.first_failure else None,
            "volumes": [volume_result_data(item) for item in result.volumes],
            "warnings": project_warnings(result.warnings),
        },
    }


# 目标目录和文件名都只能是单个叶子名，不接受盘符、目录分隔符或上级引用。
LeafName = Annotated[str, Field(pattern=r"^[^/\\:\x00]*[^/\\:\x00. ][^/\\:\x00]*$")]
_VolumeState = Annotated[VolumeState, Field(strict=False)]
BatchStateValue = Annotated[BatchState, Field(strict=False)]


class _BatchSummary(Output):
    selected: int
    completed: int
    skipped: int
    failed: int
    cancelled: int


class _Skipped(Output):
    volume: VolumeData
    skip_reason: Annotated[SkipReason, Field(strict=False)] | None
    original_task_id: str | None
    original_batch_id: str | None


class _VolumeResult(_Skipped):
    state: _VolumeState
    task_id: str | None
    filename: LeafName | None
    error: ErrorData | None
    cancelled_by_failure: bool
    warnings: list[WarningData]


class TaskData(Output):
    task_id: str
    batch_id: str
    volume: VolumeData
    state: _VolumeState
    phase: Literal["waiting", "downloading", "retrying", "merging", "fallback", "publishing", "completed", "skipped", "failed", "cancelled"]
    completed_bytes: int
    total_bytes: int | None
    filename: LeafName | None
    result: _VolumeResult | None


class Snapshot(Output):
    summary: _BatchSummary
    skipped: list[_Skipped]
    tasks: list[TaskData]


class _BatchResult(Output):
    first_failure: ErrorData | None
    volumes: list[_VolumeResult]
    warnings: list[WarningData]


class BatchData(Snapshot):
    batch_id: str
    state: BatchStateValue
    result: _BatchResult | None
