"""普通生成修复状态机：总预算、失败路由与 full 验收，不调用外部 API。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent import core, llm
from agent.budget import CodingBudget, coding_budget_scope
from runners.repair import FailureReport, RepairPolicy, execute_repairs


@pytest.mark.parametrize("text,category,artifact", [
    ("ERROR: write_validate 缺少必填参数 content", "content", "validator"),
    ("ERROR: validator 编译失败", "compile", "validator"),
    ("FAIL random: std TIMEOUT after 5s", "performance", "std"),
    ("FAIL edge: gen Opts unused key", "contract", "gen"),
    ("FAIL random: validate range error", "validation", "validator"),
])
def test_failure_route(text, category, artifact):
    report = FailureReport.parse(text)
    assert report.category == category
    assert report.artifact == artifact


def test_route_ignores_generic_advice_after_error():
    report = FailureReport.parse("FAIL random: validate range error\n【提示】gen TIMEOUT 时检查算法")
    assert report.category == "validation"


def test_structured_route_does_not_attach_irrelevant_keyword_gates():
    from agent.prompts.stages import select_repair_gates
    text = select_repair_gates("ERROR: content 截断。不要并行 write_validate; TIMEOUT", category="content")
    assert "本轮门禁 · content" in text
    assert "本轮门禁 · 超时" not in text


def run_chain(checks, fulls, *, policy=None, budget=None):
    fast = iter(checks)
    full = iter(fulls)
    events = []
    result = execute_repairs(
        initial_verification=None,
        repair=lambda action, failure, attempt: events.append((action, failure.category)),
        fast_check=lambda record: next(fast),
        full_check=lambda: events.append("full") or next(full),
        on_check=lambda text: None,
        on_progress=lambda text: None,
        budget=budget or CodingBudget(), policy=policy,
    )
    return result, events


def test_fast_ok_is_not_delivery_without_full():
    result, events = run_chain(["OK"], ["OK"])
    assert result.status == "passed"
    assert events == ["full"]


def test_full_timeout_rewrites_then_requires_full_again():
    result, events = run_chain(["OK", "OK"], ["FAIL: std TIMEOUT", "OK"])
    assert result.status == "passed"
    assert events == ["full", ("rewrite", "performance"), "full"]


def test_fast_failure_never_enters_full_until_fixed():
    result, events = run_chain(["FAIL: validate range error", "OK"], ["OK"])
    assert result.status == "passed"
    assert events == [("fix", "validation"), "full"]


def test_same_failure_escalates_once_then_stops():
    result, events = run_chain(["FAIL: validate range error"] * 3, [])
    assert result.status == "failed"
    assert events == [("fix", "validation"), ("rewrite", "validation")]
    assert result.repairs == 2


def test_fast_and_full_share_repair_budget():
    result, events = run_chain(
        ["FAIL: validate first", "OK", "OK"],
        ["FAIL: std TIMEOUT", "FAIL: validate another"],
        policy=RepairPolicy(max_repairs=2),
    )
    assert result.status == "failed"
    assert result.repairs == 2
    assert sum(isinstance(e, tuple) for e in events) == 2


def test_call_budget_stops_before_another_model_repair():
    result, events = run_chain(["FAIL: validate error"], [], budget=CodingBudget(max_calls=1, used_calls=1))
    assert result.status == "budget_exhausted"
    assert events == []


def test_one_budget_spans_separate_agent_invocations(monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "chat", lambda *args: calls.append(1) or [])
    budget = CodingBudget(max_calls=3)
    with coding_budget_scope(budget):
        core.run("first", max_steps=2, verbose=False, system_prompt="sys", tool_schemas=[])
        out = core.run("second", max_steps=2, verbose=False, system_prompt="sys", tool_schemas=[])
    assert len(calls) == 3
    assert "预算用尽（calls）" in out
    assert budget.used_calls == 3
    # 作用域退出不能影响后续任务。
    core.run("other", max_steps=1, verbose=False, system_prompt="sys", tool_schemas=[])
    assert len(calls) == 4


def test_no_more_than_two_rewrites_even_for_different_timeouts():
    policy = RepairPolicy()
    assert policy.next_action(FailureReport.parse("FAIL a: gen TIMEOUT")) == "rewrite"
    assert policy.next_action(FailureReport.parse("FAIL b: gen TIMEOUT")) == "rewrite"
    assert policy.next_action(FailureReport.parse("FAIL c: gen TIMEOUT")) == "stop"


@pytest.mark.parametrize("full_results,expect_success", [
    (["ERROR: std TIMEOUT"] * 3, False),
    (["ERROR: std TIMEOUT", "OK: full passed"], True),
])
def test_run_gen_never_returns_success_after_failed_full(
    tmp_path, monkeypatch, full_results, expect_success,
):
    from runners import agent

    rj = {"count": 15, "problem_type": "array", "constraints": {"n": {"type": "int", "min": 1, "max": 10}}, "edge_cases": []}
    (tmp_path / "gen_plan.md").write_text("existing plan", encoding="utf-8")
    monkeypatch.setattr(agent.job_store, "add_progress", lambda *args: None)
    monkeypatch.setattr(agent, "_run_range_only_agent", lambda *args, **kwargs: (deepcopy(rj), "array", True))
    monkeypatch.setattr(agent, "_verify_coding_stage", lambda record: "OK: fast")
    monkeypatch.setattr(agent, "save_good_snapshot", lambda *args, **kwargs: None)
    monkeypatch.setattr(agent, "restore_good_snapshot", lambda *args, **kwargs: None)
    monkeypatch.setattr(agent, "_log_self_check", lambda *args: None)
    checks = iter(full_results)
    monkeypatch.setattr(agent.tools, "run_self_check", lambda **kwargs: next(checks))
    cleared = []
    monkeypatch.setattr(agent, "_clear_out_pairs", lambda *args: cleared.append(args))
    calls = []
    monkeypatch.setattr(agent, "agent_run", lambda *args, **kwargs: calls.append(kwargs) or "done")
    args = (SimpleNamespace(), tmp_path, "task", "array", deepcopy(rj), None, None)
    if expect_success:
        summary, typ = agent.run_gen_agent(*args)
        assert "完整自检通过" in summary
        assert cleared == []
    else:
        with pytest.raises(RuntimeError, match="同一失败反复出现"):
            agent.run_gen_agent(*args)
        assert len(cleared) == 1
    assert len(calls) <= 3  # 初版 + 最多两次 rewrite，full 不再另开新预算
