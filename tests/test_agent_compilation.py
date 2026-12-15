"""Exercise tool permissions, repairs and verification with a local compiler and a scripted model."""
import json
import shutil

import pytest

from agent import core, llm, prompts, tools
from agent.tools import context
from runners import agent


VALIDATOR = "#include <cstdio>\nint main(){int n;return std::scanf(\"%d\",&n)!=1 || n!=7;}"
GENERATOR = '#include <cstdio>\nint main(){std::puts("7");}'


@pytest.fixture
def compiler_job(tmp_path, monkeypatch):
    if not shutil.which("g++"):
        pytest.skip("g++ is required for the compiled Agent workflow")
    work = tmp_path / "job with spaces"
    work.mkdir()
    monkeypatch.setattr(context, "_SANDBOX", tmp_path / "include with spaces")
    context._SANDBOX.mkdir()
    (context._SANDBOX / "value.h").write_text("#define ANSWER 49\n", encoding="utf-8")
    token = context._job_ctx.set(context.JobContext(work))
    try:
        yield work
    finally:
        context._job_ctx.reset(token)


def test_failed_rewrite_invalidates_binary_then_identical_previous_source_rebuilds(compiler_job):
    assert tools.write_validate(VALIDATOR).startswith("OK")
    assert tools.write_gen(GENERATOR).startswith("OK")
    assert tools.run_gen(0).strip() == "7"
    assert "unchanged" in tools.write_gen(GENERATOR)
    invalid = "int main(){ invalid c++; }"
    assert tools.write_gen(invalid).startswith("ERROR")
    assert (compiler_job / "gen.cpp").read_text(encoding="utf-8") == invalid
    assert not (compiler_job / context._exe("gen")).exists()
    assert tools.run_gen(0).startswith("ERROR")
    assert tools.write_gen(GENERATOR).startswith("OK")
    assert tools.run_gen(0).strip() == "7"


def test_self_check_uses_configured_standard_even_with_an_old_local_executable(tmp_path):
    (tmp_path / context._exe("std")).touch()
    command = 'python "current solution.py"'
    token = context._job_ctx.set(context.JobContext(tmp_path, std_cmd=command))
    try:
        assert context._resolve_std_cmd() == command
    finally:
        context._job_ctx.reset(token)


def test_coder_requires_actual_self_check_after_fix(compiler_job, monkeypatch):
    from agent.llm import Action

    plan = {"count": 15, "constraints": {"n": [1, 10]}, "edge_cases": []}
    assert tools.write_range(json.dumps(plan)).startswith("OK")
    rc, _, err = context._compile_cpp(
        "std.cpp", "std", content='#include "value.h"\n#include <cstdio>\nint main(){std::printf("%d",ANSWER);}'
    )
    assert rc == 0, err
    rounds = iter([
        [Action("write_gen", {"content": "int main(){ syntax error }"}, "g1"),
         Action("write_validate", {"content": VALIDATOR}, "v1")],
        [Action("finish", {"summary": "完成"}, "early")],
        [Action("write_gen", {"content": GENERATOR}, "g2")],
        [Action("finish", {"summary": "修复后自检通过"}, "done")],
    ])
    monkeypatch.setattr(llm, "chat", lambda messages, schemas: next(rounds))
    events = []
    result = core.run("生成值为 7 的测例", max_steps=4, verbose=False,
                      system_prompt=prompts.build_coder_prompt("array"), tool_schemas=agent.CODER_TOOL_SCHEMAS,
                      write_check_discipline=True, self_check_fast=True, self_check_args={"skip_special": True},
                      on_event=lambda step, name, args, preview: events.append((step, name, preview)))
    assert result == "修复后自检通过"
    assert any(step == 1 and name == "write_gen" and "ERROR" in preview for step, name, preview in events)
    assert any(step == 2 and name == "finish" and "ERROR" in preview for step, name, preview in events)
    assert tools.run_validate(tools.run_gen(20)).startswith("OK")
    assert tools.run_std("7\n").strip() == "49"


@pytest.mark.parametrize("summary", ["失败：题面有冲突", "预算用尽"])
def test_existing_range_does_not_turn_unfinished_review_into_approval(tmp_path, monkeypatch, summary):
    monkeypatch.setattr(agent.job_store, "add_progress", lambda *args: None)
    monkeypatch.setattr(agent, "agent_run", lambda *args, **kwargs: summary)
    with pytest.raises(RuntimeError, match="审核未完成"):
        agent._run_range_only_agent(None, tmp_path, "求和", "1 <= n <= 10", "", "array", None,
                                    existing_range={"count": 15, "constraints": {"n": [1, 10]}, "edge_cases": []})
