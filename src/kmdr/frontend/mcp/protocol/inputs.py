"""工具参数与发现共用同一份严格模型；来源授权和卷归属另由引擎检查。"""

from __future__ import annotations

from typing import Annotated, TypeVar, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from pydantic.json_schema import SkipJsonSchema

_T = TypeVar("_T")
# 省略时供处理器检查 None；显式 null 既不在发现的 Schema 中，也不能通过校验。
Omittable = Annotated[Union[_T, SkipJsonSchema[None]], Field(default_factory=lambda: None)]
NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]
Positive = Annotated[int, Field(gt=0)]


class Arguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False, hide_input_in_errors=True)

    @field_validator("*", mode="before")
    @classmethod
    def _reject_null(cls, value):
        if value is None:
            raise ValueError("请省略不需要的参数")
        return value
