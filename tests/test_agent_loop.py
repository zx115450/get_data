"""Mock LLM 的 Agent 循环：nudge / range-only / 阶段切换 / 写代码门禁。"""
from __future__ import annotations

import threading

import pytest

from agent import core, llm
from agent.llm import Action
from agent.tools import context

VALID_RANGE = '{"count":15,"constraints":{"n":[1,10]},"edge_cases":[]}'


@pytest.fixture
def job_dir(tmp_path):
    token = context._job_ctx.set(context.JobContext(tmp_path))
    try:
        yield tmp_path
    finally:
        context._job_ctx.reset(token)


def _act(name: str, args: dict | None = None, tid: str = "tc1") -> Action:
    return Action(name=name, args=args or {}, tool_call_id=tid)


def _finish_schema():
    return {"type": "function", "function": {"name": "finish", "parameters": {}}}


def _tool_schema(name: str):
    return {"type": "function", "function": {"name": name, "parameters": {}}}


@pytest.fixture
def mock_chat(monkeypatch):
    queue: list[list[Action]] = []

    def feed(*batches: list[Action]):
        queue.extend(batches)

    def _chat(messages, schemas):
        if not queue:
            return []
        return queue.pop(0)

    monkeypatch.setattr(llm, "chat", _chat)
    return feed


@pytest.fixture
def mock_dispatch(monkeypatch):
    def _dispatch(name, args):
        return f"OK: {name}"

    monkeypatch.setattr("agent.tools.dispatch", _dispatch)
    monkeypatch.setattr(core.tools, "dispatch", _dispatch)
    return _dispatch


class TestNudge:
    def test_nudge_then_finish(self, mock_chat, mock_dispatch):
        mock_chat([], [_act("finish", {"summary": "done"})])
        events = []
        out = core.run(
            "task",
            max_steps=10,
            verbose=False,
            system_prompt="sys",
            tool_schemas=[_finish_schema()],
            on_event=lambda *a: events.append(a),
        )
        assert out == "done"
        assert any(e[1] == "nudge" for e in events)

    def test_too_many_nudges_gives_up(self, mock_chat):
        mock_chat([], [], [], [])
        out = core.run(
            "task",
            max_steps=10,
            verbose=False,
            system_prompt="sys",
            tool_schemas=[_finish_schema()],
        )
        assert "预算用尽" in out


class TestRangeOnly:
    def test_write_range_auto_finish(self, mock_chat, job_dir):
        mock_chat([_act("write_range", {"content": VALID_RANGE})])
        out = core.run(
            "写 range",
            max_steps=5,
            verbose=False,
            system_prompt="sys",
            tool_schemas=[_tool_schema("write_range"), _finish_schema()],
        )
        assert "range.json" in out


    def test_write_range_retry_after_error(self, mock_chat, monkeypatch, job_dir):
        n = {"i": 0}

        def _dispatch(name, args):
            n["i"] += 1
            if n["i"] == 1:
                return "ERROR: range.json 校验失败:\n- count too small"
            return core.tools.write_range(args["content"])

        monkeypatch.setattr(core.tools, "dispatch", _dispatch)
        monkeypatch.setattr("agent.tools.dispatch", _dispatch)
        mock_chat(
            [_act("write_range", {"content": "{}"}, "t1")],
            [_act("write_range", {"content": VALID_RANGE}, "t2")],
        )
        out = core.run(
            "写 range",
            max_steps=5,
            verbose=False,
            system_prompt="sys",
            tool_schemas=[_tool_schema("write_range"), _finish_schema()],
        )
        assert "range.json" in out
        assert n["i"] == 2

    def test_write_range_same_step_only_once(self, mock_chat, monkeypatch, job_dir):
        n = {"i": 0}

        def _dispatch(name, args):
            n["i"] += 1
            return core.tools.write_range(args["content"])

        monkeypatch.setattr(core.tools, "dispatch", _dispatch)
        monkeypatch.setattr("agent.tools.dispatch", _dispatch)
        events = []
        mock_chat([
            _act("write_range", {"content": VALID_RANGE}, "t1"),
            _act("write_range", {"content": '{"count":20}'}, "t2"),
        ])
        out = core.run(
            "写 range",
            max_steps=5,
            verbose=False,
            system_prompt="sys",
            tool_schemas=[_tool_schema("write_range"), _finish_schema()],
            on_event=lambda *a: events.append(a),
        )
        assert "range.json" in out
        assert n["i"] == 1
        blocked = [e for e in events if e[1] == "write_range" and isinstance(e[3], str) and "同轮连写" in e[3]]
        assert blocked


class TestStageSwitch:
    def test_switch_updates_prompt_and_schemas(self):
        messages = [{"role": "system", "content": "RANGE"}]
        stage_prompts = {"range": "RANGE", "gen": "GEN"}
        stage_schemas = {
            "range": [_tool_schema("write_range")],
            "gen": [_tool_schema("write_gen"), _finish_schema()],
        }
        new_stage, new_schemas = core._switch_stage(
            messages,
            "range",
            "gen",
            stage_prompts,
            stage_tool_schemas=stage_schemas,
            current_schemas=stage_schemas["range"],
            verbose=False,
            step=1,
        )
        assert new_stage == "gen"
        assert messages[0]["content"] == "GEN"
        assert any(m.get("role") == "user" for m in messages)
        names = {(s.get("function") or {}).get("name") for s in new_schemas}
        assert "write_gen" in names


class TestWriteCheckDiscipline:
    def test_rejects_write_after_self_check_ok(self, mock_chat, monkeypatch):
        def _dispatch(name, args):
            if name == "run_self_check":
                return "OK: self_check passed"
            return f"OK: {name}"

        monkeypatch.setattr(core.tools, "dispatch", _dispatch)
        monkeypatch.setattr("agent.tools.dispatch", _dispatch)
        monkeypatch.setattr(core.tools, "run_self_check", lambda **args: _dispatch("run_self_check", args))

        mock_chat(
            [_act("run_self_check", {})],
            [_act("write_gen", {"content": "x"})],
            [_act("finish", {"summary": "done"})],
        )
        events = []
        out = core.run(
            "task",
            max_steps=10,
            verbose=False,
            system_prompt="sys",
            write_check_discipline=True,
            tool_schemas=[
                _tool_schema("write_gen"),
                _tool_schema("write_validate"),
                _tool_schema("run_self_check"),
                _finish_schema(),
            ],
            on_event=lambda *a: events.append(a),
        )
        assert out == "done"
        write_events = [e for e in events if e[1] == "write_gen"]
        assert write_events
        assert any(isinstance(e[3], str) and "禁止" in e[3] for e in write_events)


class TestWriteContentRetry:
    @pytest.mark.parametrize("tool", [
        "write_gen", "write_validate", "write_special_gen", "write_special_check", "write_checker",
    ])
    def test_nudge_retries_only_failed_tool(self, tool, monkeypatch):
        monkeypatch.setattr(core.tools, "dispatch", lambda name, args: (
            f"ERROR: {name} 的 content 来自截断 JSON 恢复，未写入。"
        ))
        batches = iter([
            [_act(tool, {"content": "truncated", "_args_recovered": True})],
            [_act("finish", {"summary": "done"})],
        ])
        snapshots = []

        def chat(messages, schemas):
            snapshots.append(list(messages))
            return next(batches)

        monkeypatch.setattr(llm, "chat", chat)
        core.run(
            "task", max_steps=3, verbose=False, system_prompt="sys",
            tool_schemas=[_tool_schema(tool), _finish_schema()],
        )
        follow = snapshots[-1][-1]["content"]
        assert f"只调用一次 {tool}" in follow
        if tool != "write_gen":
            assert "只调用一次 write_gen" not in follow


class TestTokenBudgetInLoop:
    def test_budget_stops_loop(self, monkeypatch):
        def _boom(messages, schemas):
            raise llm.TokenBudgetExceeded("已用 100 tokens，达到上限")

        monkeypatch.setattr(llm, "chat", _boom)
        out = core.run(
            "task",
            max_steps=3,
            verbose=False,
            system_prompt="sys",
            tool_schemas=[_finish_schema()],
        )
        assert "预算用尽" in out


def test_rejections_reply_by_call_id_and_preserve_allowed_siblings(monkeypatch):
    phases = []
    invoked = []
    def chat(messages, schemas):
        phases.append([msg for msg in messages if msg["role"] == "tool"])
        if len(phases) == 1:
            return [_act("write_gen", {}, "hidden"), _act("finish", {"_args_parse_failed": True}, "invalid"),
                    _act("read_file", {"path": "plan.md"}, "valid")]
        return [_act("finish", {"summary": "ok"})]

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(core.tools, "dispatch", lambda name, args: invoked.append(name) or "plan")
    assert core.run("task", verbose=False, tool_schemas=[_tool_schema("read_file"), _finish_schema()]) == "ok"
    assert invoked == ["read_file"]
    outcomes = {msg["tool_call_id"]: msg["content"] for msg in phases[-1]}
    assert outcomes["hidden"].startswith("ERROR") and outcomes["invalid"].startswith("ERROR")
    assert outcomes["valid"] == "plan"


def test_hidden_finish_cannot_end_the_loop(mock_chat, mock_dispatch):
    mock_chat([_act("finish", {"summary": "unexpected early exit"})])
    events = []
    result = core.run("task", verbose=False, max_steps=1, tool_schemas=[_tool_schema("read_file")],
                      on_event=lambda *event: events.append(event))
    assert result == "预算用尽"
    assert events[0][1] == "finish" and events[0][3].startswith("ERROR")


@pytest.mark.parametrize("reason", ["invalid", "quota", "allowed"])
def test_parallel_writers_apply_gates_and_inherit_job_context(reason, mock_chat, monkeypatch, job_dir):
    calls = []
    monkeypatch.setattr(core.tools, "dispatch", lambda name, args: calls.append((name, core.tools._wd())) or "OK")
    args = {"_args_parse_failed": True} if reason == "invalid" else {"content": "gen"}
    mock_chat([_act("write_gen", args, "g"), _act("write_validate", {"content": "val"}, "v")], [_act("finish")])
    core.run("task", verbose=False, tool_schemas=[_tool_schema("write_gen"), _tool_schema("write_validate"),
                                                _finish_schema()],
             tool_limits={"write_gen": 0} if reason == "quota" else None)
    expected = ["write_gen", "write_validate"] if reason == "allowed" else ["write_validate"]
    assert sorted(calls) == [(name, job_dir) for name in expected]


@pytest.mark.parametrize("existing", [(), ("gen",), ("validator",), ("gen", "validator")])
def test_only_cold_pair_builds_run_in_worker_threads(existing, mock_chat, monkeypatch, job_dir):
    for binary in existing:
        (job_dir / context._exe(binary)).touch()
    caller = threading.get_ident()
    calls = []

    def dispatch(name, args):
        calls.append((name, threading.get_ident()))
        return "OK"

    monkeypatch.setattr(core.tools, "dispatch", dispatch)
    mock_chat([_act("write_validate", {"content": "val"}, "v"), _act("write_gen", {"content": "gen"}, "g")],
              [_act("finish")])
    core.run("task", verbose=False, tool_schemas=[_tool_schema("write_gen"), _tool_schema("write_validate"),
                                                _finish_schema()])
    if existing:
        assert calls == [("write_validate", caller), ("write_gen", caller)]
    else:
        assert sorted(name for name, _ in calls) == ["write_gen", "write_validate"]
        assert all(thread != caller for _, thread in calls)


@pytest.mark.parametrize("existing", [None, "{}", "[]", VALID_RANGE])
def test_range_review_requires_actual_valid_file(existing, job_dir, mock_chat):
    if existing:
        (job_dir / "range.json").write_text(existing, encoding="utf-8")
    mock_chat([_act("finish", {"summary": "复用: 约束一致"})],
              [_act("finish", {"summary": "失败：缺少可复用的范围"})])
    result = core.run("task", verbose=False, tool_schemas=[_tool_schema("write_range"), _finish_schema()])
    assert result == ("复用: 约束一致" if existing == VALID_RANGE else "失败：缺少可复用的范围")


def test_range_write_switches_to_gen_in_staged_run(job_dir, mock_chat):
    mock_chat([_act("write_range", {"content": VALID_RANGE})], [_act("finish", {"summary": "gen complete"})])
    assert core.run("task", verbose=False, stage_prompts={"range": "range", "gen": "gen"},
                    stage_tool_schemas={"range": [_tool_schema("write_range"), _finish_schema()],
                                        "gen": [_finish_schema()]}) == "gen complete"


@pytest.mark.parametrize(("check", "writer", "discipline"), [
    ("run_self_check", "write_gen", "write_check_discipline"),
    ("run_checker_self_check", "use_builtin_checker", "checker_write_discipline"),
    ("run_checker_self_check", "use_checker_template", "checker_write_discipline"),
])
def test_only_checked_artifact_can_finish(check, writer, discipline, mock_chat, monkeypatch):
    invoked = []
    def dispatch(name, args):
        invoked.append((name, args))
        return "OK"

    monkeypatch.setattr(core.tools, "dispatch", dispatch)
    monkeypatch.setattr(core.tools, "run_self_check", lambda **args: dispatch("run_self_check", args))
    writer_args = {"content": "late"} if writer == "write_gen" else {"name": "wcmp"}
    mock_chat([_act("finish", {"summary": "premature"})],
              [_act(check, {}, "check"), _act(writer, writer_args, "late"),
               _act("finish", {"summary": "same turn"}, "finish")],
              [_act("finish", {"summary": "verified"})])
    result = core.run("task", verbose=False, tool_schemas=[_tool_schema(check), _tool_schema(writer), _finish_schema()],
                      **{discipline: True})
    assert result == "verified"
    assert invoked == [(check, {"fast_mode": True} if check == "run_self_check" else {})]


def test_failed_check_followed_by_write_requires_a_new_check(mock_chat, monkeypatch):
    invoked = []
    monkeypatch.setattr(core.tools, "dispatch", lambda name, args: "ERROR: bad" if name == "run_self_check" else "OK")
    monkeypatch.setattr(core.tools, "ensure_self_check_prereqs", lambda **kw: (True, "ready"))
    def check(**kw):
        invoked.append(kw)
        return "ERROR: bad" if len(invoked) == 1 else "OK"
    monkeypatch.setattr(core.tools, "run_self_check", check)
    mock_chat([_act("run_self_check", {}, "c"), _act("write_gen", {"content": "fix"}, "w")], [_act("finish")])
    assert core.run("task", verbose=False, write_check_discipline=True,
                    tool_schemas=[_tool_schema("run_self_check"), _tool_schema("write_gen"), _finish_schema()]) == "done"
    assert invoked == [{"fast_mode": True}, {"fast_mode": True}]
