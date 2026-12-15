"""Pure stage substitutes. Never pass input to a model, compiler, interpreter, or shell."""
from __future__ import annotations

from dataclasses import dataclass

from .contracts import (
    Allocation, Answers, ApprovalCard, MultiQuestion, NumberQuestion, Option, DataPlan,
    QuestionSet, SingleQuestion, StageOutput, TextQuestion,
)
from .state import NEXT, Stage

EXECUTOR_VERSION = "preview-v1"
STAGE_NAMES: dict[str, str] = {
    "S1": "需求分析与澄清", "S2": "数据方案规划", "S3": "方案批准",
    "S4": "代码准备与自检", "S5": "批量生成", "S6": "验收与交付",
}
COVERAGE_LABELS = {"small": "小规模", "boundary": "边界", "random": "随机", "stress": "压力"}


@dataclass(frozen=True)
class PreviewInput:
    stage: Stage
    answers: Answers | None = None
    plan: DataPlan | None = None


def questions() -> QuestionSet:
    return QuestionSet(title="演练：补充造数要求", questions=[
        NumberQuestion(kind="number", id="total_files", label="目标测试文件数",
                       context="指配对的 .in/.out 文件组数，不是文件内的测试组数。", min_value=1, max_value=200),
        MultiQuestion(kind="multi", id="coverage", label="必需覆盖类型", context="每种至少分配一组。",
                      min_choices=1, max_choices=4,
                      options=[Option(value=key, label=label) for key, label in COVERAGE_LABELS.items()]),
        SingleQuestion(kind="single", id="comparison", label="演练采用的输出比较方式",
                       context="此选择只记录演练意图，不产生实际 Checker。",
                       options=[Option(value="tokens", label="按词比较"), Option(value="strict", label="严格文本比较")]),
        TextQuestion(kind="text", id="note", label="补充约束（没有时填“无”）",
                     context="原样保留用户说明，不由系统推断题意。"),
    ])


def validate_answers(card: QuestionSet, answers: Answers) -> None:
    card.validate_answers(answers)
    if "total_files" in answers and "coverage" in answers and answers["total_files"] < len(answers["coverage"]):
        raise ValueError("每种必需覆盖至少需要一组文件，请提高文件数或减少覆盖类型。")


def execute_preview(work: PreviewInput) -> QuestionSet | StageOutput:
    if work.stage == "S1":
        if work.answers is None:
            return questions()
        validate_answers(questions(), work.answers)
        return StageOutput(title="已记录用户确认的资料与目标", details=[
            f"目标为 {work.answers['total_files']} 组文件。",
            "资料仅保存为快照。演练没有自动分析题面、核验输入语义或验证标程。",
            f"附加说明：{work.answers['note']}。",
        ])
    if work.stage == "S2":
        assert work.answers is not None
        validate_answers(questions(), work.answers)
        categories = work.answers["coverage"]
        total = work.answers["total_files"]
        base, rem = divmod(total, len(categories))
        plan = DataPlan(total_files=total, allocations=[Allocation(category=key, count=base + int(index < rem))
                           for index, key in enumerate(categories)], comparison=work.answers["comparison"],
                           note=work.answers["note"])
        return StageOutput(title="数据分配方案已准备", plan=plan, details=[
            "本方案只用于检验确认流程：按用户选择的类型均分，余数按选择顺序分配。",
            "请在批准前查看数量；修改分配会生成新版本并使旧确认失效。",
        ])
    assert work.plan is not None
    if work.stage == "S4":
        return StageOutput(title="代码准备与自检演练", details=[
            "未生成、编译或运行任何代码；标程、生成器、Validator 和 Checker 均未验证。",
        ])
    if work.stage == "S5":
        return StageOutput(title="批量生成演练", details=[
            f"批准方案包含 {work.plan.total_files} 组文件；实际生成 0 组，无可验收的 .in/.out。",
        ])
    return StageOutput(title="工作流演练完成", details=[
        "逐阶段授权已走完。没有执行质量门禁、生成数据包或证明标程正确，不属于造数成功。",
    ])


def approval_for(stage: Stage, output: StageOutput, output_digest: str) -> ApprovalCard:
    target = NEXT[stage]
    return ApprovalCard(title=f"批准进入「{STAGE_NAMES[target]}」演练", summary=output, next_stage=target,
                        next_action="完成下一阶段的确定性替身；不调用模型、不执行代码、不产生可下载文件。",
                        output_digest=output_digest)
