"""计划缓存命中与失效：不调用模型、编译器或真实流水线。"""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from runners import agent


_PLAN = "\n".join([
    "1. 输入格式：先 n 再数组，按输入顺序输出",
    "2. 范围：opt n，全部约束来自 range.json",
    "3. 多测：无多测，固定一个实例",
    "4. 规模分层：用 index 解轴，小中大分层",
    "5. edge_cases：edge_n1 / edge_nmax",
    "6. validator：readInt + skipBlanks + readEof",
    "7. 复杂度 O(n)，K=500",
    "8. 实现思路：include testlib.h；registerGen；write_gen",
])
_RANGE = {
    "count": 18,
    "problem_type": "array",
    "constraints": {"n": {"type": "int", "min": 1, "max": 100}},
    "edge_cases": ["edge_n1", "edge_nmax"],
}


class _ReachedCoder(Exception):
    pass


def _run_to_coder(monkeypatch, tmp_path, *, reused, planned_text=_PLAN):
    planner_calls = []
    coder_tasks = []
    monkeypatch.setattr(agent.job_store, "add_progress", lambda *args: None)
    monkeypatch.setattr(agent, "_run_range_only_agent", lambda *args, **kwargs: (
        deepcopy(_RANGE), "array", reused,
    ))
    monkeypatch.setattr(agent, "_build_planner_few_shot_block", lambda *args: "")

    def plan(*args, **kwargs):
        planner_calls.append(args)
        return planned_text

    def code(task, **kwargs):
        coder_tasks.append(task)
        raise _ReachedCoder

    monkeypatch.setattr(agent, "chat_text", plan)
    monkeypatch.setattr(agent, "agent_run", code)
    with pytest.raises(_ReachedCoder):
        agent.run_gen_agent(
            SimpleNamespace(), tmp_path, "完整上下文", "array", deepcopy(_RANGE), None, None,
        )
    return planner_calls, coder_tasks[0]


@pytest.mark.parametrize("reused", [True, False])
def test_matching_fingerprint_reuses_plan_despite_count_change(tmp_path, monkeypatch, reused):
    old_range = deepcopy(_RANGE)
    old_range["count"] = 30
    (tmp_path / agent.PLAN_FILE).write_text(_PLAN, encoding="utf-8")
    (tmp_path / agent.PLAN_RANGE_FP_FILE).write_text(
        agent._plan_range_fingerprint(old_range), encoding="utf-8",
    )
    calls, task = _run_to_coder(monkeypatch, tmp_path, reused=reused)
    assert calls == []
    assert _PLAN in task


def test_reused_range_does_not_override_stale_plan_fingerprint(tmp_path, monkeypatch):
    (tmp_path / agent.PLAN_FILE).write_text("旧计划不能复用", encoding="utf-8")
    (tmp_path / agent.PLAN_RANGE_FP_FILE).write_text("旧指纹", encoding="utf-8")
    calls, task = _run_to_coder(monkeypatch, tmp_path, reused=True)
    assert len(calls) == 1
    assert "旧计划不能复用" not in task
    assert _PLAN in task


def test_empty_plan_regenerated_even_if_range_reused(tmp_path, monkeypatch):
    (tmp_path / agent.PLAN_FILE).write_text("  \n", encoding="utf-8")
    calls, task = _run_to_coder(monkeypatch, tmp_path, reused=True)
    assert len(calls) == 1
    assert _PLAN in task


def test_legacy_plan_without_fingerprint_reused_only_for_unchanged_range(tmp_path, monkeypatch):
    (tmp_path / agent.PLAN_FILE).write_text(_PLAN, encoding="utf-8")
    calls, _ = _run_to_coder(monkeypatch, tmp_path, reused=True)
    assert calls == []
    assert (tmp_path / agent.PLAN_RANGE_FP_FILE).read_text(encoding="utf-8") == (
        agent._plan_range_fingerprint(_RANGE)
    )


def test_failed_stale_plan_removal_never_feeds_old_plan_to_coder(tmp_path, monkeypatch):
    path = tmp_path / agent.PLAN_FILE
    path.write_text("STALE_PLAN_MUST_NOT_REACH_CODER", encoding="utf-8")
    (tmp_path / agent.PLAN_RANGE_FP_FILE).write_text("stale", encoding="utf-8")
    original_unlink = Path.unlink

    def denied_unlink(self, *args, **kwargs):
        if self == path:
            raise PermissionError("file locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", denied_unlink)
    calls, task = _run_to_coder(monkeypatch, tmp_path, reused=False, planned_text="")
    assert len(calls) == 1
    assert "STALE_PLAN_MUST_NOT_REACH_CODER" not in task
    assert "完整上下文" in task
    assert "无 gen_plan 回退" in task
