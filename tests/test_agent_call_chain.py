"""Integration checks for per-job spans at the agent and SDK boundaries."""
import hashlib
import json
from unittest.mock import MagicMock

import pytest
from openai.types.chat import ChatCompletion

from agent import core, llm
from agent.chain_report import format_chain, read_chain
from agent.tools import context, run as run_tools
from agent.trace import trace_context


def _reply(*calls):
    tool_calls = [{"id": f"id-{n}", "type": "function",
                   "function": {"name": name, "arguments": json.dumps(args)}}
                  for n, (name, args) in enumerate(calls)]
    return ChatCompletion.model_validate({
        "id": "fixture", "created": 0, "model": "fixture", "object": "chat.completion",
        "choices": [{"index": 0, "finish_reason": "tool_calls",
                     "message": {"role": "assistant", "content": None, "tool_calls": tool_calls}}],
    })


def _rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_sdk_retry_and_parallel_writers_have_correlated_spans(tmp_path, monkeypatch):
    client = MagicMock()
    secret = "private-fixture-value"
    client.chat.completions.create.side_effect = [
        RuntimeError(f"429 {secret}"),
        _reply(("write_validate", {"content": secret}), ("write_gen", {"content": secret})),
        _reply(("finish", {"summary": secret})),
    ]
    monkeypatch.setattr(llm, "_chat_client", lambda: client)
    model = "https://fixture.invalid/" + secret
    monkeypatch.setattr(llm, "_model", lambda: model)
    monkeypatch.setattr(llm, "_retry_wait_seconds", lambda attempt: 0)
    monkeypatch.setenv("LLM_RETRY_MAX", "1")
    monkeypatch.setenv("LLM_MAX_TOTAL_TOKENS", "0")
    llm.get_settings.cache_clear()
    monkeypatch.setattr(core.tools, "_wd", lambda: tmp_path)
    monkeypatch.setattr(core.tools, "dispatch", lambda name, args: f"OK: {secret}")
    events_path = tmp_path / "agent_trace.jsonl"
    schemas = [s for s in core.tools.TOOL_SCHEMAS if s["function"]["name"] in {"write_gen", "write_validate", "finish"}]
    with trace_context(path=events_path, job_id="fixture"):
        assert core.run(secret, verbose=False, system_prompt=secret, tool_schemas=schemas) == secret

    path = tmp_path / "call_chain.jsonl"
    assert secret not in path.read_text(encoding="utf-8")
    rows = _rows(path)
    root, = [row for row in rows if row["name"] == "agent.run"]
    assert root["status"] == "OK" and {row["trace_id"] for row in rows} == {root["trace_id"]}
    assert all(row["end_time_ns"] >= row["start_time_ns"] for row in rows)
    models = [r for r in rows if r["name"] == "agent.model"]
    requests = [r for r in rows if r["name"] == "llm.request"]
    assert [m["attributes"]["step"] for m in models] == [1, 2]
    assert all(m["parent_span_id"] == root["span_id"] for m in models)
    assert [(r["attributes"]["attempt"], r["status"]) for r in requests] == [(1, "ERROR"), (2, "OK"), (1, "OK")]
    assert all(r["attributes"]["model_sha256"] == hashlib.sha256(model.encode()).hexdigest() for r in requests)
    assert all(r["attributes"]["prompt_revision"] == hashlib.sha256(secret.encode()).hexdigest() for r in requests)
    assert [r["parent_span_id"] for r in requests] == [models[i]["span_id"] for i in (0, 0, 1)]
    tools = {r["span_id"]: r for r in rows if r["name"] == "agent.tool"}
    events = _rows(events_path)
    assert [e["tool"] for e in events] == ["write_validate", "write_gen", "finish"]
    for event in events:
        tool = tools[event["span_id"]]
        assert tool["parent_span_id"] == root["span_id"]
        assert tool["attributes"] == {"tool": event["tool"], "step": event["step"], "auto": False}


def test_text_and_embedding_record_only_available_provenance(tmp_path, monkeypatch):
    client = MagicMock()
    client.chat.completions.create.return_value = _reply()
    client.embeddings.create.return_value.data = [MagicMock(embedding=[0.5])]
    monkeypatch.setattr(llm, "_chat_client", lambda: client)
    monkeypatch.setattr(llm, "_embedding_client", lambda: client)
    monkeypatch.setattr(llm, "_model", lambda: "private-chat")
    monkeypatch.setattr(llm, "_embedding_model", lambda: "private-embedding")
    with trace_context(path=tmp_path / "agent_trace.jsonl"):
        llm.chat_text("私有系统规则", "private-user")
        llm.chat_text("另一版系统规则", "private-user")
        assert llm.embed_text("private-user") == [0.5]
    path = tmp_path / "call_chain.jsonl"
    assert all(value not in path.read_text(encoding="utf-8") for value in ("private-", "系统规则"))
    first, second, embedding = [r["attributes"] for r in _rows(path)]
    assert first["prompt_revision"] == hashlib.sha256("私有系统规则".encode()).hexdigest()
    assert second["prompt_revision"] == hashlib.sha256("另一版系统规则".encode()).hexdigest()
    assert first["model_sha256"] == second["model_sha256"] == hashlib.sha256(b"private-chat").hexdigest()
    assert embedding["model_sha256"] == hashlib.sha256(b"private-embedding").hexdigest()
    assert "prompt_revision" not in embedding


@pytest.mark.parametrize(("writer", "check", "discipline"), [
    ("write_gen", "run_self_check", "write_check_discipline"),
    ("write_checker", "run_checker_self_check", "checker_write_discipline"),
])
def test_failed_automatic_check_and_explicit_finish_are_errors(tmp_path, monkeypatch, writer, check, discipline):
    private = "private-diagnostics"
    actions = iter([[llm.Action(writer, {"content": private})], [llm.Action("finish", {"summary": "失败：" + private})]])
    monkeypatch.setattr(llm, "chat", lambda *_: next(actions))
    monkeypatch.setattr(core.tools, "_wd", lambda: tmp_path)
    monkeypatch.setattr(core.tools, "dispatch", lambda name, args: "OK")
    monkeypatch.setattr(core.tools, "ensure_self_check_prereqs", lambda **kwargs: (True, "ready"))
    monkeypatch.setattr(core.tools, check, lambda **kwargs: "ERROR: " + private)
    schemas = [s for s in core.tools.TOOL_SCHEMAS if s["function"]["name"] in {writer, check, "finish"}]
    with trace_context(path=tmp_path / "agent_trace.jsonl", job_id="fixture"):
        assert core.run(private, verbose=False, tool_schemas=schemas, **{discipline: True}) == "失败：" + private
    path = tmp_path / "call_chain.jsonl"
    assert private not in path.read_text(encoding="utf-8")
    spans = _rows(path)
    auto_check, = [r for r in spans if r["attributes"].get("tool") == check]
    assert auto_check["status"] == "ERROR" and auto_check["attributes"]["auto"] is True
    assert next(r for r in spans if r["attributes"].get("tool") == "finish")["status"] == "ERROR"
    assert next(r for r in spans if r["name"] == "agent.run")["status"] == "ERROR"


def test_unknown_tool_and_budget_failure_only_record_fixed_metadata(tmp_path, monkeypatch):
    private = "private-dynamic-tool"
    calls = iter([[llm.Action(private, {})], llm.TokenBudgetExceeded(private)])

    def chat(*args):
        item = next(calls)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(llm, "chat", chat)
    with trace_context(path=tmp_path / "agent_trace.jsonl", job_id="fixture"):
        result = core.run("task", verbose=False, tool_schemas=[{"function": {"name": private}}])
    assert result.startswith("预算用尽") and private in result
    path = tmp_path / "call_chain.jsonl"
    assert private not in path.read_text(encoding="utf-8")
    spans = _rows(path)
    tool, = [r for r in spans if r["name"] == "agent.tool_rejected"]
    assert tool["status"] == "ERROR" and tool["attributes"]["tool"] == "other"
    assert next(r for r in spans if r["name"] == "agent.run")["status"] == "ERROR"


def test_raw_stdout_and_file_contents_are_not_diagnostics(tmp_path, monkeypatch):
    diagnostic = "ERROR std rc=7: solver failed"
    program_results = iter([(0, "FAIL\n", ""), (0, diagnostic, ""), (7, "", "solver failed"),
                            (0, "ERROR: generated input\n", ""), (124, "", "timed out")])
    monkeypatch.setattr(run_tools, "safe_run", lambda *args, **kwargs: next(program_results))
    monkeypatch.setattr(run_tools, "_wd", lambda: tmp_path)
    monkeypatch.setattr(context, "_wd", lambda: tmp_path)
    path = tmp_path / "notes.txt"
    path.write_text("ERROR\nnotes\n", encoding="utf-8")
    with trace_context(path=tmp_path / "agent_trace.jsonl"):
        def call(name, args):
            result, _ = core._call_tool(name, args, 1)
            return result

        assert call("run_std", {"input_text": "1"}) == "FAIL\n"
        assert call("run_std", {"input_text": "2"}) == diagnostic
        assert call("run_std", {"input_text": "3"}) == diagnostic
        assert call("run_gen", {"seed": 0}) == "ERROR: generated input\n"
        assert call("run_gen", {"seed": 1}).startswith("ERROR gen TIMEOUT after ")
        assert call("read_file", {"path": str(path)}) == "ERROR\nnotes\n"
        assert "not found (resolved: " in call("read_file", {"path": str(tmp_path / "missing")})
        missing_range = call("read_range", {})
        (tmp_path / "range.json").write_text(missing_range, encoding="utf-8")
        assert call("read_range", {}) == missing_range
    rows = _rows(tmp_path / "call_chain.jsonl")
    assert [row["status"] for row in rows] == ["OK", "OK", "ERROR", "OK", "ERROR", "OK", "ERROR", "ERROR", "OK"]


def test_rejected_finish_survives_successful_retry_in_errors_only_report(tmp_path, monkeypatch):
    batches = iter([[llm.Action("finish", {"summary": "premature"})],
                    [llm.Action("run_self_check", {})],
                    [llm.Action("finish", {"summary": "done"})]])
    monkeypatch.setattr(llm, "chat", lambda *_: next(batches))
    dispatched = []
    monkeypatch.setattr(core.tools, "dispatch", lambda name, args: dispatched.append(name) or "OK")
    monkeypatch.setattr(core.tools, "run_self_check", lambda **args: dispatched.append("run_self_check") or "OK")
    schemas = [s for s in core.tools.TOOL_SCHEMAS if s["function"]["name"] in {"run_self_check", "finish"}]
    path = tmp_path / "agent_trace.jsonl"
    with trace_context(path=path):
        assert core.run("task", verbose=False, tool_schemas=schemas, write_check_discipline=True) == "done"
    assert dispatched == ["run_self_check"]
    rows = _rows(tmp_path / "call_chain.jsonl")
    rejected, = [row for row in rows if row["name"] == "agent.tool_rejected"]
    assert rejected["attributes"] == {"tool": "finish", "step": 1} and rejected["status"] == "ERROR"
    assert _rows(path)[0]["span_id"] == rejected["span_id"]
    report = read_chain(tmp_path, errors_only=True)
    assert report["error_count"] == 1 and "agent.tool_rejected" in format_chain(report)
