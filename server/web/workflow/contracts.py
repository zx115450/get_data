from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StrictInt, StrictStr, StringConstraints, model_validator

from ..schemas import Input, PositiveVersion, Text, Title, _nonblank
from .range_contract import ConstraintEvidence, MachineRange, Variable
from .state import Stage

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Explanation = Annotated[Text, AfterValidator(_nonblank), Field(max_length=1000)]
Count = Annotated[int, Field(strict=True, ge=1, le=200)]


class Option(Input):
    value: Identifier
    label: Title


class Question(Input):
    id: Identifier
    label: Title
    context: Explanation


class TextQuestion(Question):
    kind: Literal["text"]
    max_length: Count = 200


class NumberQuestion(Question):
    kind: Literal["number"]
    min_value: Count
    max_value: Count

    @model_validator(mode="after")
    def bounds(self):
        if self.min_value > self.max_value:
            raise ValueError("数字问题的上下界无效")
        return self


class ChoiceQuestion(Question):
    options: list[Option] = Field(min_length=2, max_length=10)

    @model_validator(mode="after")
    def options_unique(self):
        if len({opt.value for opt in self.options}) != len(self.options):
            raise ValueError("选项标识不可重复")
        return self


class SingleQuestion(ChoiceQuestion):
    kind: Literal["single"]


class MultiQuestion(ChoiceQuestion):
    kind: Literal["multi"]
    min_choices: Annotated[int, Field(strict=True, ge=1, le=10)]
    max_choices: Annotated[int, Field(strict=True, ge=1, le=10)]

    @model_validator(mode="after")
    def bounds(self):
        if not self.min_choices <= self.max_choices <= len(self.options):
            raise ValueError("选择数量上下界无效")
        return self


QuestionCard = Annotated[TextQuestion | NumberQuestion | SingleQuestion | MultiQuestion, Field(discriminator="kind")]
Answer = StrictInt | StrictStr | Annotated[list[StrictStr], Field(max_length=10)]
Answers = Annotated[dict[Identifier, Answer], Field(max_length=12)]


class QuestionSet(Input):
    kind: Literal["questions"] = "questions"
    title: Title
    questions: list[QuestionCard] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({question.id for question in self.questions}) != len(self.questions):
            raise ValueError("问题标识不可重复")
        return self

    def validate_answers(self, answers: Answers) -> None:
        if set(answers) != {question.id for question in self.questions}:
            raise ValueError("必须回答当前卡片的全部问题，且不能提交其他字段。")
        for question in self.questions:
            value = answers[question.id]
            if isinstance(question, TextQuestion):
                valid = (type(value) is str and value.strip() and len(value) <= question.max_length
                         and "\x00" not in value and all(not 0xD800 <= ord(ch) <= 0xDFFF for ch in value))
            elif isinstance(question, NumberQuestion):
                valid = type(value) is int and question.min_value <= value <= question.max_value
            else:
                options = {opt.value for opt in question.options}
                if isinstance(question, SingleQuestion):
                    valid = type(value) is str and value in options
                else:
                    valid = (type(value) is list and question.min_choices <= len(value) <= question.max_choices
                             and all(type(item) is str for item in value) and len(set(value)) == len(value)
                             and set(value) <= options)
            if not valid:
                raise ValueError(f"「{question.label}」的回答不符合要求。")


Coverage = Literal["small", "boundary", "random", "stress"]


class Allocation(Input):
    category: Coverage
    count: Count


class AllocationPlan(Input):
    total_files: Count
    allocations: list[Allocation] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def check_allocation(self):
        if len({item.category for item in self.allocations}) != len(self.allocations):
            raise ValueError("覆盖分类不能重复")
        if sum(item.count for item in self.allocations) != self.total_files:
            raise ValueError("覆盖分类的数量之和必须等于文件总数")
        return self


class DataPlan(AllocationPlan):
    comparison: Literal["tokens", "strict"]
    judge: Literal["standard", "spj"] = "standard"
    note: Explanation
    machine_range: MachineRange | None = None
    range_evidence: dict[Variable, ConstraintEvidence] | None = None

    @model_validator(mode="after")
    def machine_range_consistency(self):
        if self.machine_range is None:
            if self.range_evidence is not None:
                raise ValueError("约束引用必须对应 range.json")
            return self
        if self.range_evidence is None or self.range_evidence.keys() != self.machine_range.constraints.keys():
            raise ValueError("每个变量必须有对应的约束引用")
        if self.machine_range.count != self.total_files:
            raise ValueError("range.json 的文件数必须与分配总数一致")
        boundary_files = sum(item.count for item in self.allocations if item.category == "boundary")
        if bool(boundary_files) != bool(self.machine_range.edge_cases) or len(self.machine_range.edge_cases) > boundary_files:
            raise ValueError("必须为每种边界类型至少分配一个文件；无边界配额时不能声明边界类型")
        return self


class StageOutput(Input):
    title: Title
    details: list[Explanation] = Field(min_length=1, max_length=12)
    plan: DataPlan | None = None


class ApprovalCard(Input):
    kind: Literal["approval"] = "approval"
    title: Title
    summary: StageOutput
    next_stage: Stage | None
    next_action: Explanation
    output_digest: Digest


DecisionCard = Annotated[QuestionSet | ApprovalCard, Field(discriminator="kind")]


class DecisionInput(Input):
    expected_version: PositiveVersion
    fingerprint: Digest


class AnswerRequest(DecisionInput):
    action: Literal["answer"]
    answers: Answers


class ApproveRequest(DecisionInput):
    action: Literal["approve"]


class RejectRequest(DecisionInput):
    action: Literal["reject"]
    reason: Explanation


class RevisePlanRequest(DecisionInput):
    action: Literal["revise_plan"]
    allocation: AllocationPlan
    reason: Explanation


DecisionRequest = Annotated[AnswerRequest | ApproveRequest | RejectRequest | RevisePlanRequest, Field(discriminator="action")]
