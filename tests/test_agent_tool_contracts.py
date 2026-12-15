"""Model-facing tool contracts, bounded execution and per-run replay protection."""
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from agent import core, llm, tools
from agent.tools import checker, context
from agent.trace import trace_context


@pytest.fixture
def job(tmp_path):
    directory = tmp_path / "job"
    with tools.job_context(directory):
        yield directory


@pytest.mark.parametrize(("name", "args"), [
    ("run_gen", {"seed": True}), ("run_gen", {"seed": "5"}), ("read_file", {"path": "f", "full": "false"}),
    ("run_std", {}), ("run_self_check", {"tiny_mode": True}), ("run_checker_self_check", {"count": 0}),
    ("read_range", []), ("finish", {"summary": False}), ("finish", {"unsupported": "value"}),
])
def test_invalid_input_never_enters_handler(monkeypatch, name, args):
    monkeypatch.setitem(tools.FUNCTIONS, name, lambda **kwargs: pytest.fail("unexpected dispatch"))
    assert tools.dispatch(name, args).startswith("ERROR")


def test_registry_has_complete_primitive_contracts_and_rejects_nontext_or_crashing_handlers(monkeypatch):
    assert {s["function"]["name"] for s in tools.TOOL_SCHEMAS} == set(tools.FUNCTIONS)
    assert all(s["function"]["parameters"]["additionalProperties"] is False for s in tools.TOOL_SCHEMAS)
    secret = "PRIVATE-DATA"
    monkeypatch.setitem(tools.FUNCTIONS, "read_range", lambda: {"value": secret})
    result = tools.dispatch("read_range", {})
    assert result.startswith("ERROR") and secret not in result
    calls = []

    def handler(content):
        calls.append(content)
        raise OSError(secret)

    monkeypatch.setitem(tools.FUNCTIONS, "write_gen", handler)
    result = tools.dispatch("write_gen", {"code": "example"})
    assert result.startswith("ERROR") and secret not in result and calls == ["example"]


def test_demo_enforces_its_advertised_toolset(tmp_path, monkeypatch):
    import main
    from config import settings

    visible = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "validate_runtime", lambda **kwargs: None)

    def chat(messages, schemas):
        visible.append({s["function"]["name"] for s in schemas})
        if len(visible) == 1:
            return [llm.Action("write_checker", {"content": "no"}, "blocked"),
                    llm.Action("write_file", {"path": "hello.txt", "content": "55"}, "hello")]
        assert messages[-2]["tool_call_id"] == "blocked" and messages[-2]["content"].startswith("ERROR")
        assert messages[-1]["tool_call_id"] == "hello" and messages[-1]["content"].startswith("OK")
        return [llm.Action("finish", {}, "done")]

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setitem(tools.FUNCTIONS, "write_checker", lambda **kw: pytest.fail("hidden checker executed"))
    main.cmd_demo()
    assert visible == [{"write_file", "read_file", "finish"}] * 2
    assert (tmp_path / "out" / "hello.txt").read_text(encoding="utf-8") == "55"


def test_only_runner_selects_self_check_scope(job, monkeypatch):
    checked = []
    monkeypatch.setattr(tools, "run_self_check", lambda **settings: checked.append(settings) or "OK")
    rounds = iter([[llm.Action("run_self_check", {"skip_special": True}, "skip")],
                   [llm.Action("run_self_check", {}, "check")], [llm.Action("finish", {}, "end")]])
    monkeypatch.setattr(llm, "chat", lambda *_: next(rounds))
    assert core.run("test", verbose=False, self_check_args={"special_only": True}, write_check_discipline=True) == "done"
    assert checked == [{"fast_mode": True, "special_only": True}]


def test_file_paths_stay_within_current_job(job):
    outside = job.parent / "external.txt"
    outside.write_text("private", encoding="utf-8")
    for path in ("../external.txt", str(outside), str(outside.parent / "gen.cpp")):
        assert tools.dispatch("read_file", {"path": path}).startswith("ERROR")
        assert tools.dispatch("write_file", {"path": path, "content": "oops"}).startswith("ERROR")
    if context.os.name == "nt":
        for path in ("notes:secret", "NUL", "C:relative", "\\\\remote-box\\share\\doc"):
            assert tools.dispatch("read_file", {"path": path}).startswith("ERROR")
    assert outside.read_text(encoding="utf-8") == "private"
    assert tools.dispatch("write_file", {"path": "notes/info.txt", "body": "valid"}).startswith("OK")
    assert tools.dispatch("read_file", {"path": str(job / "notes" / "info.txt")}) == "valid"


def test_link_to_external_directory_is_rejected(job):
    outside = job.parent / "external"
    outside.mkdir()
    (outside / "doc.txt").write_text("private", encoding="utf-8")
    try:
        (job / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        if context.os.name != "nt":
            pytest.skip("symlink creation unavailable")
        # Creating directory junctions requires no developer mode or symlink privilege.
        import _winapi

        try:
            _winapi.CreateJunction(str(outside), str(job / "link"))
        except PermissionError:
            pytest.skip("job filesystem forbids symlinks and junctions")
    assert tools.dispatch("read_file", {"path": "link/doc.txt"}).startswith("ERROR")
    assert tools.dispatch("write_file", {"path": "link/doc.txt", "content": "changed"}).startswith("ERROR")
    assert (outside / "doc.txt").read_text(encoding="utf-8") == "private"


def test_replay_and_rejected_controls_have_no_side_effects(job, monkeypatch):
    secret = "private-source-here"
    (job / "answer.txt").write_text("ERROR " + secret, encoding="utf-8")
    writer_calls = []
    monkeypatch.setitem(tools.FUNCTIONS, "write_gen", lambda content: writer_calls.append(content) or "OK")
    rounds = iter([
        [llm.Action("write_gen", {"source": secret}, "1"), llm.Action("write_file", {"path": "gen.cpp", "content": secret}, "2"),
         llm.Action("write_file", {"path": "range.json", "content": "{}"}, "3"), llm.Action("read_file", {"path": "answer.txt"}, "4")],
        [llm.Action("write_gen", {"content": secret}, "1"), llm.Action("finish", {"invalid_field": 1}, "5")],
        [llm.Action("write_gen", {"content": secret}, "6")],
        [llm.Action("finish", {"summary": "done"}, "7")],
    ])
    monkeypatch.setattr(llm, "chat", lambda *_: next(rounds))
    schemas = [s for s in tools.TOOL_SCHEMAS if s["function"]["name"] in {"write_gen", "write_file", "read_file", "finish"}]
    path = job / "agent_trace.jsonl"
    with trace_context(path=path):
        assert core.run("test", tool_schemas=schemas, tool_limits={"write_gen": 2}, verbose=False) == "done"
    assert writer_calls == [secret, secret]
    assert not (job / "range.json").exists()
    assert not (job / "errors").exists()
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [r["outcome"] for r in events] == ["ok", "rejected", "rejected", "ok", "rejected", "rejected", "ok", "ok"]
    assert events[3]["result"] == "OK" and events[3]["result_chars"] == len("ERROR " + secret)
    assert all(secret not in p.read_text(encoding="utf-8") for p in job.glob("*.jsonl"))


def test_checker_overlapping_calls_keep_independent_scratch_files(job, monkeypatch):
    (job / context._exe("checker")).touch()
    checkpoint = Barrier(2)
    monkeypatch.setattr(checker, "_wd", lambda: job)

    def check(argv, *, timeout, cwd):
        assert timeout == context.CHECKER_TIMEOUT_S
        checkpoint.wait(timeout=5)
        inputs = [Path(path).read_text(encoding="utf-8") for path in argv[1:]]
        assert inputs == [inputs[0]] * 3
        return 0, inputs[0], ""

    monkeypatch.setattr(checker, "safe_run", check)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda s: checker.run_checker(s, s, s), ["one", "two"]))
    assert "stdout: one" in results[0] and "stdout: two" in results[1]
    assert not list(job.glob(".checker-*"))


def test_cli_contracts_match_execution_and_guide_search_is_local(monkeypatch, capsys):
    import main
    from runners.agent import CODER_TOOL_SCHEMAS, GEN_FIXER_TOOL_SCHEMAS, RANGE_TOOL_SCHEMAS

    monkeypatch.setattr(sys, "argv", ["main.py", "tool-contracts"])
    main.main()
    payload = json.loads(capsys.readouterr().out)
    entries = {item["name"]: item for item in payload["tools"]}
    assert payload["version"] == 1 and entries.keys() == tools.FUNCTIONS.keys()
    assert all(row["input_schema"]["type"] == "object" and row["output_schema"] == {"type": "string"}
               for row in entries.values())
    name = "search_authoring_guides"
    assert all(name in {s["function"]["name"] for s in group} for group in (CODER_TOOL_SCHEMAS, GEN_FIXER_TOOL_SCHEMAS))
    assert name not in {s["function"]["name"] for s in RANGE_TOOL_SCHEMAS}
    assert entries[name]["input_schema"]["properties"]["query"]["maxLength"] == 240
    assert tools.dispatch(name, {"query": "x" * 241}).startswith("ERROR")
    assert "[指南 " in tools.dispatch(name, {"query": "不连通图 不可达"})


def test_audit_brackets_real_dispatch_and_reports_replay_without_raw_io(job, monkeypatch):
    audit = job / "tool_audit.jsonl"
    events = job / "agent_trace.jsonl"
    private = "私有例子\nsecret-Z"
    result = "OK: " + private
    args = {"content": private}
    started_seen = []

    def write(content):
        started_seen.extend(json.loads(line)["phase"] for line in audit.read_text(encoding="utf-8").splitlines())
        return result

    monkeypatch.setitem(tools.FUNCTIONS, "write_gen", write)
    rounds = iter([[llm.Action("write_gen", {"code": private}, "old")], [llm.Action("write_gen", args, "old")],
                   [llm.Action("finish", {"summary": "done"}, "end")]])
    monkeypatch.setattr(llm, "chat", lambda *_: next(rounds))
    with trace_context(path=events):
        assert core.run("test", verbose=False) == "done"
    assert started_seen == ["started"]
    audit_text = audit.read_text(encoding="utf-8")
    assert "secret-Z" not in audit_text and "私有" not in audit_text
    rows = [json.loads(line) for line in audit_text.splitlines()]
    assert [r["phase"] for r in rows] == ["started", "finished", "rejected", "started", "finished"]
    first, done, replay = rows[:3]
    canonical = json.dumps(["write_gen", args], sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    assert first["input_sha256"] == replay["input_sha256"] == hashlib.sha256(canonical).hexdigest()
    assert first["input_bytes"] == len(canonical) and first["step"] == 1
    assert done["output_sha256"] == hashlib.sha256(result.encode()).hexdigest() and done["output_bytes"] == len(result.encode())
    assert first["span_id"] == done["span_id"] and first["trace_id"] == done["trace_id"]
    assert done["status"] == "ok" and replay["status"] == "duplicate" and replay["span_id"] != first["span_id"]
    assert len(events.read_text(encoding="utf-8").splitlines()) == 3


def test_guide_audit_includes_only_verified_references(job, monkeypatch):
    from knowledge.guide_search import verified_references

    tool = "search_authoring_guides"
    args = {"query": "不连通图 不可达"}
    with trace_context(path=job / "agent_trace.jsonl"):
        result, _ = core._call_tool(tool, args, 1)
        refs = verified_references(result)
        assert refs
        fake = "[指南 graphs/forged@123456789abc · private-title]\nprivate-passage"
        monkeypatch.setitem(tools.FUNCTIONS, tool, lambda **kwargs: fake)
        core._call_tool(tool, args, 2)
        monkeypatch.setitem(tools.FUNCTIONS, tool, lambda **kwargs: "ERROR: " + result)
        core._call_tool(tool, args, 3)
    raw = (job / "tool_audit.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in raw.splitlines()]
    assert rows[1]["knowledge_refs"] == refs and rows[3]["knowledge_refs"] == []
    assert all("knowledge_refs" not in row for row in rows if row["phase"] != "finished" or row["status"] != "ok")
    assert "private-" not in raw and "不连通" not in raw and "forged" not in raw


def test_compile_timeout_has_no_implicit_retry(job, monkeypatch):
    calls = []

    def expired(argv, *, timeout, cwd):
        calls.append(timeout)
        return 124, "", "timeout"

    monkeypatch.setattr(context, "safe_run", expired)
    rc, _, _ = context._compile_cpp("gen.cpp", "gen", content="source", timeout=5, stack_bytes=4096)
    assert calls == [5] and rc == 124 and not (job / context._exe("gen")).exists()
