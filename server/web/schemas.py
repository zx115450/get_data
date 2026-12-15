from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_serializer, model_validator

from .security import ACCOUNT_PATTERN
from .workflow.state import ExecutionMode, Stage, Status


def _safe_text(value: str) -> str:
    if "\x00" in value or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise ValueError("文本包含非法字符")
    return value


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("文本不能为空白")
    return value


def _label(value: str) -> str:
    return _nonblank(_safe_text(value.strip()))


Text = Annotated[str, AfterValidator(_safe_text)]
Title = Annotated[str, StringConstraints(max_length=160), AfterValidator(_label)]
PositiveVersion = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]
Username = Annotated[str, StringConstraints(pattern=ACCOUNT_PATTERN)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    username: Username
    password: Text = Field(min_length=1, max_length=256, repr=False)


class Identity(BaseModel):
    id: UUID
    username: str
    role: Literal["user", "admin"]
    csrf_token: str


class Materials(Input):
    statement: Annotated[Text, AfterValidator(_nonblank)] = Field(min_length=1, max_length=80_000)
    input_description: Text = Field(default="", max_length=24_000)
    output_description: Text = Field(default="", max_length=24_000)
    standard_source: Annotated[Text, AfterValidator(_nonblank)] = Field(min_length=1, max_length=128_000)
    generator_source: Text = Field(default="", max_length=128_000)
    validator_source: Text = Field(default="", max_length=128_000)
    language: Literal["cpp", "python"]
    time_limit_ms: int | None = Field(default=None, strict=True, ge=1, le=60_000)
    memory_limit_mb: int | None = Field(default=None, strict=True, ge=1, le=65_536)


class NewProblem(Input):
    title: Title
    materials: Materials


class NewRevision(Input):
    expected_version: PositiveVersion
    materials: Materials


class ProblemInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    current_revision: int
    created_at: datetime


class RevisionInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    problem_id: UUID
    number: int
    digest: str
    created_at: datetime


class RevisionDetail(RevisionInfo):
    materials: Materials


class NewConversation(Input):
    problem_id: UUID
    title: Title


class ConversationInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    problem_id: UUID
    title: str
    created_at: datetime


class NewMessage(Input):
    text: Annotated[Text, AfterValidator(_nonblank)] = Field(min_length=1, max_length=8_000)


class TextBlock(BaseModel):
    type: Literal["text"]
    markdown: str


class ThinkingBlock(BaseModel):
    type: Literal["thinking"]
    markdown: str


MaterialField = Literal["statement", "input_description", "output_description"]


class ChoiceOption(Input):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80), AfterValidator(_safe_text)]
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000), AfterValidator(_safe_text)]
    field: MaterialField | None = None


class ChoicesBlock(Input):
    type: Literal["choices"]
    purpose: Literal["clarify", "plan", "start", "statement", "input_description", "output_description",
                     "materials", "resume"]
    options: list[ChoiceOption] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def distinct_options(self):
        replace_purposes = {"statement", "input_description", "output_description", "materials"}
        if self.purpose == "start":
            if len(self.options) != 1:
                raise ValueError("start 需要恰好一个可直接开跑的目标选项。")
        elif self.purpose in {"statement", "input_description", "output_description"}:
            if len(self.options) != 1:
                raise ValueError(f"{self.purpose} 需要恰好一份可替换的正文。")
            option = self.options[0]
            field = option.field or self.purpose  # type: ignore[assignment]
            if field != self.purpose:
                raise ValueError(f"{self.purpose} 的 field 必须与 purpose 一致。")
            object.__setattr__(option, "field", field)
        elif self.purpose == "materials":
            if not 1 <= len(self.options) <= 3:
                raise ValueError("materials 需要 1–3 个可替换字段。")
            fields = []
            for option in self.options:
                if option.field not in {"statement", "input_description", "output_description"}:
                    raise ValueError("materials 每个选项都要标明 field。")
                fields.append(option.field)
            if len(set(fields)) != len(fields):
                raise ValueError("materials 不能重复同一个字段。")
        elif self.purpose == "resume":
            if len(self.options) != 1 or self.options[0].value not in {"generator", "validator", "pack"}:
                raise ValueError("resume 需要恰好一个可继续的阶段。")
        elif len(self.options) < 2:
            raise ValueError("clarify/plan 至少需要两个选项。")
        if self.purpose not in replace_purposes:
            for option in self.options:
                if len(option.value) > 8_000:
                    raise ValueError("选项内容过长。")
        for values in ([o.label for o in self.options], [o.value for o in self.options]):
            if len({" ".join(value.split()).casefold() for value in values}) != len(values):
                raise ValueError("选项的标签和内容必须各自不重复。")
        return self


class MessageInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    seq: int
    role: Literal["user", "assistant"]
    blocks: (tuple[TextBlock] | tuple[TextBlock, ChoicesBlock]
             | tuple[ThinkingBlock, TextBlock] | tuple[ThinkingBlock, TextBlock, ChoicesBlock])
    created_at: datetime


class MessageWindow(BaseModel):
    messages: list[MessageInfo]
    has_older: bool


class AnalysisPolicy(Input):
    provider: Annotated[str, StringConstraints(max_length=80), AfterValidator(_label)]
    model: Title
    max_calls: int = Field(strict=True, ge=1, le=5)
    max_output_tokens: int = Field(strict=True, ge=10_000, le=100_000)


class AnalysisConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    provider: str
    model: str
    max_calls: int
    max_output_tokens: int


class NewRun(Input):
    input_revision: PositiveVersion
    config_revision: PositiveVersion
    goal: Annotated[Text, AfterValidator(_nonblank)] = Field(min_length=1, max_length=8_000)
    acknowledge_analysis: StrictBool


class PlanningConfig(AnalysisConfig):
    max_calls: Literal[1]
    destination: str
    data_scope: tuple[str, ...]
    scope_version: str


class NewPlanningRun(Input):
    input_revision: PositiveVersion
    config_revision: PositiveVersion
    scope_version: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    goal: Annotated[Text, AfterValidator(_nonblank)] = Field(min_length=1, max_length=8_000)
    acknowledge_external_model: StrictBool
    source_ask_seq: Annotated[int, Field(strict=True, ge=1, le=2**63-1)] | None = None

    @model_serializer(mode="wrap")
    def canonical_request(self, handler):
        data = handler(self)
        if self.source_ask_seq is None:
            # A retry of a plan created before Ask links existed has the original body digest.
            data.pop("source_ask_seq", None)
        return data


class NewPreviewRun(Input):
    input_revision: PositiveVersion
    goal: Annotated[Text, AfterValidator(_nonblank)] = Field(min_length=1, max_length=8_000)
    acknowledge_preview: StrictBool


class RunCommand(Input):
    expected_version: PositiveVersion


class RunSnapshot(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    problem_id: UUID
    input_revision: int
    config_revision: int | None
    goal: str
    status: Status
    stage: Stage
    version: int
    last_event_seq: int
    created_at: datetime
    execution_mode: ExecutionMode = "record_only"
    plan_revision: int | None = None
    error_code: str | None = None


class EventInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    seq: int
    run_id: UUID
    run_version: int
    kind: Literal["run.state_changed", "run.finished", "stage.started", "stage.completed",
                  "stage.interrupted", "stage.failed", "decision.created", "decision.resolved", "plan.updated", "planning.draft"]
    payload: dict
    created_at: datetime
