"""下载选择与选项、预览结果和接收回执。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, model_validator

from ...protocol.inputs import Arguments, NonBlank, Omittable, Positive
from ...protocol.results import Output
from ..shared.books import BookArguments, BookData, VolumeData, VolumeFilterType
from ..shared.snapshots import BatchStateValue, LeafName, Snapshot

Format = Literal["epub", "mobi"]
Method = Literal["refer", "direct"]


class Filters(Arguments):
    model_config = ConfigDict(json_schema_extra={"minProperties": 1})

    type: Omittable[VolumeFilterType]
    indices: Omittable[list[int]]
    max_size_mb: Omittable[Annotated[float, Field(ge=0)]]
    limit: Omittable[Positive]

    @model_validator(mode="after")
    def _require_filter(self):
        if not self.model_fields_set:
            raise ValueError("全选请明确指定类型 all")
        return self


class Download(BookArguments):
    model_config = ConfigDict(json_schema_extra={"oneOf": [{"required": ["volume_ids"]}, {"required": ["filters"]}]})

    volume_ids: Omittable[list[NonBlank]]
    filters: Omittable[Filters]
    format: Omittable[Format]
    method: Method = "refer"
    use_pool: bool = False
    vip: bool = False
    multipart: Literal["auto", "disable", "try"] = "auto"

    @model_validator(mode="after")
    def _require_selection(self):
        if (self.volume_ids is None) == (self.filters is None):
            raise ValueError("卷标识与筛选条件必须且只能提供一项")
        return self


class _Check(Output):
    required_mb: float
    available_mb: float | None
    quota_known: bool
    insufficient: bool


class _PlanSummary(Output):
    selected: int
    pending: int
    skipped: int


class PlanData(Output):
    book: BookData
    selected: list[VolumeData]
    pending: list[VolumeData]
    skipped: list[VolumeData]
    target_dir: LeafName
    format: Format
    method: Method
    use_pool: bool
    estimate_mb: float
    check: _Check
    summary: _PlanSummary


class SubmissionData(Snapshot):
    batch_id: str | None
    state: BatchStateValue | None
    target_dir: LeafName
