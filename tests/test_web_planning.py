from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from server.web.planning_transport import OpenAIPlanningTransport
from server.web.workflow.contracts import QuestionSet, StageOutput
from server.web.workflow.plan_schema import MODEL_DRAFT_FORMAT, coerce_wire_draft
from server.web.workflow.planning import (
    ModelReply, PlanningInput, PlanningResult, PlanningSource, Policy, execute_planning, plan_json_text,
    planning_approval, structure_feedback,
)
from server.web.workflow.state import State, TransitionError

ANSWERS = {"total_files": 15, "coverage": ["small", "boundary"], "comparison": "strict", "note": "无", "judge": "standard"}
DRAFT = {
    "kind": "plan", "allocation": {"total_files": 15, "allocations": [
        {"category": "small", "count": 5}, {"category": "boundary", "count": 10},
    ]},
    "constraints": {"n": {"type": "int", "min": 1, "max": 100}},
    "edge_cases": ["edge_n_min", "edge_n_max"], "special_constraints": [],
    "evidence": {"n": {"field": "statement", "quote": "1 ≤ n ≤ 100"}}, "remarks": [],
}


def _work():
    source = PlanningSource.from_revision({
        "statement": "给定整数 n，1 ≤ n ≤ 100。", "input_description": "一个整数 n", "output_description": "输出 n",
        "standard_source": "NEVER SEND THIS SOURCE", "memory_limit_mb": 256,
    }, "测试边界")
    return PlanningInput("S2", source, Policy("test-model", 2048), ANSWERS, ("用户确认输入",))


def _provider(payload):
    return Mock(return_value=ModelReply(json.dumps(payload, ensure_ascii=False), 150, 76))


def test_clarification_does_not_call_model_and_rejects_unsupported_judge():
    send = Mock(side_effect=AssertionError("S1 cannot call the model"))
    work = replace(_work(), stage="S1", answers=None)
    assert isinstance(execute_planning(work, send), QuestionSet)
    summary = execute_planning(replace(work, answers=ANSWERS), send)
    assert isinstance(summary, StageOutput)
    approval = planning_approval("S1", summary, "a" * 64, work.policy)
    assert "OpenAI" in approval.next_action and approval.next_stage == "S2"
    assert any("小规模、边界" in detail for detail in approval.summary.details)
    assert approval.summary.plan is None
    with pytest.raises(ValueError, match="不支持"):
        execute_planning(replace(work, answers={**ANSWERS, "judge": "interactive"}), send)
    spj = execute_planning(replace(work, answers={**ANSWERS, "judge": "spj"}), send)
    assert isinstance(spj, StageOutput)
    assert any("特殊判题" in detail for detail in spj.details)
    send.assert_not_called()


def test_spj_plan_records_answer_check_without_layout():
    result = execute_planning(replace(_work(), answers={**ANSWERS, "judge": "spj", "comparison": "strict"}), _provider(DRAFT))
    assert isinstance(result, PlanningResult) and result.output is not None
    plan = result.output.plan
    assert plan.comparison == "tokens" and plan.judge == "spj"
    assert any("特殊判题" in item for item in plan.machine_range.special_constraints)


def test_planner_uses_approved_projection_and_existing_range_contract():
    send = _provider(DRAFT)
    work = _work()
    result = execute_planning(work, send)
    send.assert_called_once()
    _, _, user = send.call_args.args
    assert set(json.loads(user)) == {"statement", "input_description", "output_description", "goal", "approved_requirements"}
    assert "NEVER SEND" not in user
    assert isinstance(result, PlanningResult) and result.error_code is None
    plan = result.output.plan
    assert (plan.total_files, plan.comparison) == (15, "strict")
    assert plan.machine_range.memory_limit_mb == 256
    assert plan.machine_range.constraints["n"].max == 100
    assert planning_approval("S2", result.output, "b" * 64, work.policy).next_stage is None
    ready = State("WAITING_USER", "S2").accept_plan()
    assert ready.status == "PLAN_READY" and ready.stage == "S2"
    with pytest.raises(TransitionError):
        ready.claim()


def test_approved_goal_fills_missing_bounds_with_its_own_evidence_source():
    work = _work()
    quote = "1 ≤ n ≤ 100"
    goal = f"生成边界数据。我确认合法输入满足 {quote}。"
    work = replace(work, source=replace(work.source, statement="读入 n，输出相反数。", goal=goal))
    review = execute_planning(replace(work, stage="S1"), Mock(side_effect=AssertionError))
    assert any(goal in detail for detail in review.details)
    evidence = {"n": {"field": "goal", "quote": quote}}
    draft = {**DRAFT, "evidence": evidence}
    result = execute_planning(work, _provider(draft))
    assert result.output.plan.range_evidence["n"].model_dump() == evidence["n"]
    # Quote/field need not be a verbatim substring of the cited source anymore.
    paraphrased = execute_planning(work, _provider({**draft, "evidence": {
        "n": {"field": "goal", "quote": "n 不超过 100"},
    }}))
    assert paraphrased.output is not None
    assert paraphrased.output.plan.range_evidence["n"].quote == "n 不超过 100"


def test_full_goal_sent_even_when_approval_shows_a_preview_and_conflict_blocks():
    work = _work()
    goal = "补" * 7980 + "我确认 n 最大为 200。"
    work = replace(work, source=replace(work.source, goal=goal))
    summary = execute_planning(replace(work, stage="S1"), Mock(side_effect=AssertionError))
    assert any(goal[:500] in detail and "完整目标" in detail for detail in summary.details)
    question = "题面给出上界 100，而提交的目标给出 200。合法上界是多少？"
    send = _provider({"kind": "blocked", "questions": [question]})
    result = execute_planning(work, send)
    _, system, user = send.call_args.args
    assert json.loads(user)["goal"] == goal and "冲突时返回 blocked" in system
    assert result.error_code == "PLANNING_NEEDS_DETAILS" and result.feedback == (question,)
    assert result.output is None


@pytest.mark.parametrize("change", [
    {"constraints": {"n": {"type": "int", "min": True, "max": 100}}},
    {"constraints": {"n": {"type": "int", "min": 10, "max": 5}}},
    {"constraints": {"n": {"type": "int", "min": 1, "max": 2 ** 31}}},
    {"constraints": {"n": {"type": "double", "min": 1, "max": float("inf"), "decimals": 4}}},
    {"constraints": {}},
])
def test_invalid_model_output_never_promotes_plan(change):
    result = execute_planning(_work(), _provider({**DRAFT, **change}))
    assert result.output is None and result.error_code == "MODEL_PLAN_STRUCTURE_INVALID"
    assert result.reply.output_tokens == 76
    assert result.feedback  # persisted for the run's planning_calls.feedback / UI


@pytest.mark.parametrize("change,check", [
    ({"std_cmd": "not allowed"}, lambda plan: plan.total_files == 15),
    ({"edge_cases": ["n_min"]}, lambda plan: plan.machine_range.edge_cases == ["edge_n_min"]),
    ({"edge_cases": []}, lambda plan: len(plan.machine_range.edge_cases) >= 1),
    ({"edge_cases": ["edge_n_min", "edge_n_min"]}, lambda plan: plan.machine_range.edge_cases == ["edge_n_min"]),
    ({"allocation": {"total_files": 16, "allocations": [{"category": "boundary", "count": 16}]}},
     lambda plan: plan.total_files == 15 and {item.category for item in plan.allocations} == {"small", "boundary"}),
    ({"allocation": {"total_files": 15, "allocations": [{"category": "boundary", "count": 15}]}},
     lambda plan: {item.category for item in plan.allocations} == {"small", "boundary"}),
    ({"allocation": {"total_files": 15, "allocations": [
        {"category": "boundary", "count": 1}, {"category": "small", "count": 14}]}},
     lambda plan: len(plan.machine_range.edge_cases) == 1),
    ({"constraints": {"n": {"type": "int", "min": 1.0, "max": 100.0}},
      "allocation": {"total_files": 15.0, "allocations": [
          {"category": "small", "count": 5.0}, {"category": "boundary", "count": 10.0}]}},
     lambda plan: plan.machine_range.constraints["n"].max == 100),
])
def test_soft_model_quirks_are_normalized(change, check):
    result = execute_planning(_work(), _provider({**DRAFT, **change}))
    assert result.output is not None and result.error_code is None
    assert check(result.output.plan)


def test_mismatched_evidence_keys_are_auto_aligned():
    result = execute_planning(_work(), _provider({**DRAFT, "evidence": {
        "m": {"field": "statement", "quote": "only m, not n"},
    }}))
    assert result.output is not None
    assert set(result.output.plan.range_evidence) == set(result.output.plan.machine_range.constraints)


def test_plan_json_text_strips_fence_and_prose():
    body = json.dumps(DRAFT, ensure_ascii=False)
    assert plan_json_text(f"```json\n{body}\n```") == body
    assert plan_json_text(f"说明如下：\n{body}\n完") == body
    fenced = execute_planning(_work(), Mock(return_value=ModelReply(f"```json\n{body}\n```", 1, 2)))
    assert fenced.error_code is None and isinstance(fenced.output, StageOutput)


def test_structure_feedback_keeps_field_paths():
    from pydantic import ValidationError
    from server.web.workflow.planning import ModelDraft
    try:
        ModelDraft.validate_json('{"kind":"plan"}')
    except ValidationError as exc:
        notes = structure_feedback(exc)
        assert notes and all(isinstance(item, str) and item for item in notes)
    assert structure_feedback(ValueError("model changed the authorized scope")) == ("模型改动了已批准的文件数或覆盖类型。",)


def test_uncertain_call_is_not_retried_and_blocking_questions_are_preserved():
    timeout = Mock(side_effect=TimeoutError("private model error"))
    result = execute_planning(_work(), timeout)
    timeout.assert_called_once()
    assert result.error_code == "MODEL_CALL_UNCERTAIN" and result.reply is None
    blocked = execute_planning(_work(), _provider({"kind": "blocked", "questions": ["是否保证连通？"]}))
    assert blocked.output is None and blocked.feedback == ("是否保证连通？",)


def test_model_never_called_without_approved_summary_or_with_oversized_request():
    send = Mock()
    work = _work()
    for candidate in (replace(work, approved_summary=()), replace(work, source=replace(work.source, statement="大" * 50_000)),
                      replace(work, stage="S4")):
        with pytest.raises(ValueError):
            execute_planning(candidate, send)
    send.assert_not_called()


def test_official_transport_uses_planning_json_schema():
    sdk = Mock()
    sdk.responses.create.return_value = SimpleNamespace(
        status="completed", output_text="{}", usage=SimpleNamespace(input_tokens=123, output_tokens=45),
    )
    assert OpenAIPlanningTransport(sdk)(Policy("fixture", 256), "system", "data") == ModelReply("{}", 123, 45)
    sdk.responses.create.assert_called_once_with(model="fixture", instructions="system", input="data", max_output_tokens=256,
                                                 text={"format": MODEL_DRAFT_FORMAT}, tools=[], store=False)


def test_official_transport_falls_back_to_json_object_when_schema_rejected():
    sdk = Mock()
    sdk.responses.create.side_effect = [
        RuntimeError("json_schema unsupported"),
        SimpleNamespace(status="completed", output_text="{}", usage=SimpleNamespace(input_tokens=1, output_tokens=2)),
    ]
    assert OpenAIPlanningTransport(sdk)(Policy("fixture", 256), "system", "data") == ModelReply("{}", 1, 2)
    assert sdk.responses.create.call_count == 2
    assert sdk.responses.create.call_args_list[0].kwargs["text"]["format"] == MODEL_DRAFT_FORMAT
    assert sdk.responses.create.call_args_list[1].kwargs["text"]["format"] == {"type": "json_object"}


def test_multi_test_plan_pins_crossed_edges_and_concrete_bands():
    draft = {**DRAFT, "constraints": {
        "T": {"type": "int", "min": 1, "max": 1000},
        "n": {"type": "int", "min": 1, "max": 100000},
        "a": {"type": "long", "min": 1, "max": 1_000_000_000},
        "sum_n": {"type": "long", "min": 1, "max": 100000},
    }, "edge_cases": ["edge_T1", "edge_n_min"], "evidence": {
        "T": {"field": "statement", "quote": "T"},
        "n": {"field": "statement", "quote": "n"},
        "a": {"field": "statement", "quote": "a"},
        "sum_n": {"field": "statement", "quote": "sum"},
    }}
    result = execute_planning(_work(), _provider(draft))
    assert result.output is not None and result.error_code is None
    edges = result.output.plan.machine_range.edge_cases
    assert edges[:2] == ["big_T_small_n", "small_T_big_n"]
    assert "edge_T1" not in edges
    text = " ".join(result.output.plan.machine_range.special_constraints + result.output.details)
    assert "bB=(index/3)%3" in text and "全组合" in text and "有限域 pool" in text
    assert "小[" in text and "大[" in text


def test_schema_array_wire_form_is_accepted():
    wire = {
        "kind": "plan",
        "allocation": {"total_files": 15, "allocations": [
            {"category": "small", "count": 5}, {"category": "boundary", "count": 10},
        ]},
        "constraints": [{"name": "n", "type": "int", "min": 1, "max": 100}],
        "edge_cases": ["edge_n_min", "edge_n_max"],
        "special_constraints": [],
        "evidence": [{"name": "n", "field": "statement", "quote": "1 ≤ n ≤ 100"}],
        "remarks": [],
    }
    assert coerce_wire_draft(wire)["constraints"] == {"n": {"type": "int", "min": 1, "max": 100}}
    result = execute_planning(_work(), _provider(wire))
    assert result.output is not None and result.error_code is None
    assert result.output.plan.machine_range.constraints["n"].max == 100
