"""Bounded range.json input; no paths, commands, tool calls, or executable content fields."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, FiniteFloat, StrictInt, StringConstraints, model_validator

from ..schemas import Input, Text, _nonblank

Variable = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")]
Note = Annotated[Text, AfterValidator(_nonblank), Field(max_length=300)]
IntBound = Annotated[StrictInt, Field(ge=-(2 ** 63), le=2 ** 63 - 1)]
RealBound = Annotated[FiniteFloat, Field(strict=True, ge=-1e18, le=1e18)]
Length = Annotated[StrictInt, Field(ge=0, le=2 ** 31 - 1)]


class IntegerRange(Input):
    type: Literal["int", "long"]
    min: IntBound
    max: IntBound

    @model_validator(mode="after")
    def bounds(self):
        if self.min > self.max or (self.type == "int" and not -(2 ** 31) <= self.min <= self.max < 2 ** 31):
            raise ValueError("整数约束超出类型范围或上下界颠倒")
        return self


class RealRange(Input):
    type: Literal["double"]
    min: RealBound
    max: RealBound
    decimals: Annotated[StrictInt, Field(ge=0, le=18)]

    @model_validator(mode="after")
    def bounds(self):
        if self.min > self.max:
            raise ValueError("浮点数约束上下界颠倒")
        return self


class StringRange(Input):
    type: Literal["string"]
    min: Length
    max: Length

    @model_validator(mode="after")
    def bounds(self):
        if self.min > self.max:
            raise ValueError("字符串长度上下界颠倒")
        return self


VariableRange = Annotated[IntegerRange | RealRange | StringRange, Field(discriminator="type")]


class ConstraintEvidence(Input):
    field: Literal["statement", "input_description", "output_description", "goal", "note"]
    quote: Note


class RangeDraft(Input):
    constraints: dict[Variable, VariableRange] = Field(min_length=1, max_length=32)
    edge_cases: list[Variable] = Field(max_length=24)
    special_constraints: list[Note] = Field(max_length=16)

    @model_validator(mode="after")
    def distinct_edges(self):
        if len(set(self.edge_cases)) != len(self.edge_cases) or "random" in self.edge_cases:
            raise ValueError("边界类型不能重复或使用保留名 random")
        return self


class MachineRange(RangeDraft):
    count: Annotated[StrictInt, Field(ge=1, le=200)]
    time_limit_ms: Annotated[StrictInt, Field(ge=1, le=60_000)] | None = None
    memory_limit_mb: Annotated[StrictInt, Field(ge=1, le=65_536)] | None = None

    @model_validator(mode="after")
    def validates_with_legacy_generator(self):
        from pipeline.gen_data import validate_range_json

        if validate_range_json(self.model_dump(exclude_none=True)):
            raise ValueError("range.json 未通过现有造数核心的结构校验")
        return self
