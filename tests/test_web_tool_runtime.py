"""Web Ask Tool Registry, Runtime, confirm policy, and read Loop."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from server.web import ask_prompt
from server.web.tools import (
    API_MAPPING,
    TOOLS,
    ToolContext,
    ToolError,
    execute,
    planned_read_tools,
    suggestion_from_purpose,
    tool_contracts,
    validate_args,
)
from server.web.tools import handlers, runtime
from server.web.tools.runtime import ToolResult


REQUIRED_READ = {
    "list_conversation_packs", "get_stage_status", "explain_generation_failure",
    "export_statement_markdown",
}
REQUIRED_ALL = REQUIRED_READ | {
    "patch_materials", "enqueue_plan", "enqueue_generation_stage",
}


def test_phase0_contracts_cover_doc_tools_and_api_mapping():
    contracts = tool_contracts()
    assert contracts["version"] == 1
    names = {row["name"] for row in contracts["tools"]}
    assert names == REQUIRED_ALL == set(TOOLS) == set(API_MAPPING)
    for row in contracts["tools"]:
        assert row["parameters"]["type"] == "object"
        assert row["parameters"].get("additionalProperties") is False
        assert row["side_effect"] in {"read", "write", "enqueue"}
        assert row["confirm"] in {"none", "soft", "hard"}
        assert row["maps_to"]
    assert TOOLS["list_conversation_packs"].confirm == "none"
    assert TOOLS["patch_materials"].confirm == "soft"
    assert TOOLS["enqueue_plan"].confirm == "hard"
    assert TOOLS["enqueue_generation_stage"].confirm == "hard"


def test_validate_args_rejects_unknown_and_bad_types():
    packs = TOOLS["list_conversation_packs"]
    assert validate_args(packs, {}) == {}
    with pytest.raises(ToolError, match="未声明"):
        validate_args(packs, {"extra": 1})
    plan = TOOLS["enqueue_plan"]
    with pytest.raises(ToolError, match="缺少"):
        validate_args(plan, {})
    with pytest.raises(ToolError, match="必须是 string"):
        validate_args(plan, {"goal": 1})
    assert validate_args(plan, {"goal": "15 组连通图"})["goal"] == "15 组连通图"
    stage = TOOLS["enqueue_generation_stage"]
    with pytest.raises(ToolError, match="枚举"):
        validate_args(stage, {"entry": "plan"})


def test_write_enqueue_require_confirm_and_side_effect_allowlist():
    ctx = ToolContext(
        db=object(), owner_id=uuid4(), conversation_id=uuid4(),
        revision=SimpleNamespace(number=1, materials={}), question="开始规划",
    )
    denied = execute("enqueue_plan", {"goal": "15 组"}, ctx)
    assert not denied.ok and denied.error_code == "SIDE_EFFECT_DENIED"

    needs_confirm = execute(
        "enqueue_plan", {"goal": "15 组"}, ctx,
        allow_side_effects=frozenset({"read", "enqueue"}),
    )
    assert not needs_confirm.ok and needs_confirm.error_code == "CONFIRM_REQUIRED"

    soft = execute(
        "patch_materials", {"fields": {"statement": "题"}}, ctx,
        allow_side_effects=frozenset({"write"}),
    )
    assert not soft.ok and soft.error_code == "CONFIRM_REQUIRED"


def test_tool_result_public_shape_is_digest_friendly():
    ok = ToolResult(name="list_conversation_packs", ok=True, data=[], duration_ms=3, attempts=1)
    assert ok.as_public() == {
        "name": "list_conversation_packs", "ok": True, "data": [], "duration_ms": 3, "attempts": 1,
    }
    err = ToolResult(
        name="get_stage_status", ok=False, error_code="DB_UNAVAILABLE",
        error_message="数据库暂时不可用。", duration_ms=1, attempts=2,
    )
    assert err.as_public()["error"] == {"code": "DB_UNAVAILABLE", "message": "数据库暂时不可用。"}
    assert "data" not in err.as_public()


def test_execute_read_tools_via_handlers(monkeypatch):
    stage = {"revision": 1, "present": {"statement": True}, "stages": {}, "busy": False}
    packs = [{"version": 1, "plan_revision": 1, "created_at": "t", "count": 15,
              "data_size_bytes": 1, "download_path": "/api/v1/runs/r/generation/j/data.zip"}]
    monkeypatch.setitem(handlers.HANDLERS, "get_stage_status", lambda ctx, args: stage)
    monkeypatch.setitem(handlers.HANDLERS, "list_conversation_packs", lambda ctx, args: packs)
    ctx = ToolContext(
        db=object(), owner_id=uuid4(), conversation_id=uuid4(),
        revision=SimpleNamespace(number=1, materials={"statement": "题"}), question="有哪些数据包版本",
    )
    got_stage, got_packs, results = runtime.read_tools_for_ask(ctx, include_packs=True)
    assert got_stage == stage and got_packs == packs
    assert [row["name"] for row in results] == ["get_stage_status", "list_conversation_packs"]
    assert all(row["ok"] for row in results)


def test_planned_read_loop_modes():
    assert planned_read_tools("qa", mode="off") == ["get_stage_status"]
    assert planned_read_tools("list_packs", mode="off") == [
        "get_stage_status", "list_conversation_packs",
    ]
    assert planned_read_tools("export_markdown", mode="off") == [
        "get_stage_status", "export_statement_markdown",
    ]
    assert planned_read_tools("explain_error", mode="off") == ["get_stage_status"]
    assert planned_read_tools("explain_error", mode="read_only") == [
        "get_stage_status", "explain_generation_failure",
    ]
    assert planned_read_tools("status", mode="full") == [
        "get_stage_status", "list_conversation_packs",
    ]
    assert len(planned_read_tools("list_packs", mode="read_only")) <= 4


def test_run_read_loop_executes_plan(monkeypatch):
    from server.web.tools.loop import run_read_loop

    calls = []

    def fake_execute(name, args, ctx, **kwargs):
        calls.append(name)
        data = {"name": name} if name != "list_conversation_packs" else [{"version": 1}]
        if name == "explain_generation_failure":
            data = {"found": False}
        return ToolResult(name=name, ok=True, data=data, duration_ms=1)

    monkeypatch.setattr(runtime, "execute", fake_execute)
    monkeypatch.setattr("server.web.tools.loop.execute", fake_execute)
    ctx = ToolContext(
        db=object(), owner_id=uuid4(), conversation_id=uuid4(),
        revision=SimpleNamespace(number=1, materials={}), question="为什么失败",
    )
    stage, packs, failure, export, results = run_read_loop(ctx, "explain_error", mode="read_only")
    assert calls == ["get_stage_status", "explain_generation_failure"]
    assert stage == {"name": "get_stage_status"}
    assert failure == {"found": False}
    assert packs is None and export is None
    assert [row["name"] for row in results] == calls


def test_execute_soft_timeout_rejects_and_retries(monkeypatch):
    """Post-execution budget: over-limit attempts yield TIMEOUT; retryable tools retry."""
    calls = {"n": 0}

    def slow_ok(ctx, args):
        del ctx, args
        calls["n"] += 1
        return {"ok": True}

    monkeypatch.setitem(handlers.HANDLERS, "list_conversation_packs", slow_ok)
    # Force every attempt over the 5000ms registry budget without real sleep.
    monkeypatch.setattr(runtime.time, "perf_counter", lambda: calls["n"] * 10.0)
    ctx = ToolContext(
        db=object(), owner_id=uuid4(), conversation_id=uuid4(),
        revision=SimpleNamespace(number=1, materials={}), question="超时",
    )
    result = execute("list_conversation_packs", {}, ctx)
    assert not result.ok and result.error_code == "TIMEOUT"
    # retry_max=2 → 1 + 2 attempts
    assert calls["n"] == 3 and result.attempts == 3

    calls["n"] = 0
    ticks = iter([0.0, 0.001, 0.002])  # under budget on a short attempt
    monkeypatch.setattr(runtime.time, "perf_counter", lambda: next(ticks, 0.002))
    ok = execute("list_conversation_packs", {}, ctx)
    assert ok.ok and ok.data == {"ok": True} and calls["n"] == 1


def test_write_tool_timeout_does_not_retry(monkeypatch):
    calls = {"n": 0}

    def slow_write(ctx, args):
        del ctx, args
        calls["n"] += 1
        return {"revision": 2}

    monkeypatch.setitem(handlers.HANDLERS, "patch_materials", slow_write)
    monkeypatch.setattr(runtime.time, "perf_counter", lambda: calls["n"] * 20.0)
    ctx = ToolContext(
        db=object(), owner_id=uuid4(), conversation_id=uuid4(),
        revision=SimpleNamespace(number=1, materials={}), question="写",
        confirmed=True,
    )
    result = execute(
        "patch_materials", {"fields": {"statement": "题"}}, ctx,
        allow_side_effects=frozenset({"write"}),
    )
    assert not result.ok and result.error_code == "TIMEOUT"
    assert calls["n"] == 1 and result.attempts == 1


def test_suggestion_from_purpose_maps_confirm_tools():
    start = suggestion_from_purpose("start", [{"label": "开始", "value": "15 组连通图"}])
    assert start["name"] == "enqueue_plan" and start["confirm"] == "hard"
    assert start["args"] == {"goal": "15 组连通图"}
    resume = suggestion_from_purpose("resume", [{"label": "打包", "value": "pack"}])
    assert resume["name"] == "enqueue_generation_stage" and resume["args"] == {"entry": "pack"}
    materials = suggestion_from_purpose("materials", [
        {"label": "题面", "value": "新题面", "field": "statement"},
        {"label": "输入", "value": "新输入", "field": "input_description"},
    ])
    assert materials["name"] == "patch_materials" and materials["confirm"] == "soft"
    assert materials["args"]["fields"] == {"statement": "新题面", "input_description": "新输入"}
    assert suggestion_from_purpose("clarify", [{"label": "a", "value": "a"}, {"label": "b", "value": "b"}]) is None


def test_ask_payload_includes_tool_results_and_failure():
    packs = [{
        "version": 1, "plan_revision": 1, "created_at": "2026-12-11T12:00:00+00:00",
        "count": 15, "data_size_bytes": 2048,
        "download_path": "/api/v1/runs/a/generation/b/data.zip",
    }]
    tool_results = [{
        "name": "get_stage_status", "ok": True, "data": {"revision": 1}, "duration_ms": 1, "attempts": 1,
    }, {
        "name": "list_conversation_packs", "ok": True, "data": packs, "duration_ms": 2, "attempts": 1,
    }]
    failure = {"found": True, "error_code": "GEN_FAILED", "detail_excerpt": "boom"}
    instructions, payload = ask_prompt.build_ask_input(
        {"statement": "题面"}, [], "有哪些数据包版本", packs=packs,
        tool_results=tool_results, failure=failure,
    )
    data = json.loads(payload)
    assert data["packs"] == packs
    assert data["tool_results"] == tool_results
    assert data["failure"] == failure
    assert "tool_results" in instructions
    assert "list_conversation_packs" in instructions
    assert "explain_generation_failure" in instructions
