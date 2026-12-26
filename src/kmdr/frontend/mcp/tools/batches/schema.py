"""批次查询和取消的输入；查询可用卷任务标识，取消只能使用批次标识。"""

from __future__ import annotations

from pydantic import ConfigDict, model_validator

from ...protocol.inputs import Arguments, NonBlank, Omittable


class GetProgress(Arguments):
    model_config = ConfigDict(json_schema_extra={"oneOf": [{"required": ["batch_id"]}, {"required": ["task_id"]}]})

    batch_id: Omittable[NonBlank]
    task_id: Omittable[NonBlank]

    @model_validator(mode="after")
    def _require_identifier(self):
        if (self.batch_id is None) == (self.task_id is None):
            raise ValueError("批次与卷任务标识必须且只能提供一项")
        return self


class CancelBatch(Arguments):
    batch_id: NonBlank
