"""阶段材料与提示词渲染解耦；正式上下文不从消息标题读取业务数据。"""
from types import SimpleNamespace

import pytest

from runners import agent
from runners.context import GenerationContext


def test_fallback_answer_description_never_becomes_gen_output():
    context = GenerationContext(
        statement="stmt", range_description="n<=10", output_description="输出 YES 或 NO",
        std_source="source", std_for_prompt="source", lang="cpp",
    )
    task = context.render_fallback_task()
    assert "标程答案，不是 gen 输出" in task
    assert "gen 的 stdout 必须是题目输入" in task
    assert "写 gen.cpp 时请确保输出格式与上述描述一致" not in task


def test_preparation_returns_fields_without_reparsing_labels(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "simplify_text", lambda text, **kwargs: "clean statement")
    monkeypatch.setattr(agent.job_store, "add_progress", lambda *args: None)
    raw_range = "first\n\n【用户文本中的标题】\nsecond"
    context = agent.prepare_generation_context(
        "raw statement", raw_range, "answer", "int main(){}", "cpp", "", "",
        None, "failure", tmp_path, SimpleNamespace(), gen_user_hint="hint",
    )
    assert isinstance(context, GenerationContext)
    assert "second" in context.range_description
    assert "用户文本中的标题" in context.range_description
    assert context.statement == "clean statement"
    assert context.std_source == "int main(){}"
    assert context.user_requirements == "hint"
    assert context.resume_failure == "failure"


def test_context_is_authoritative_and_does_not_parse_task(tmp_path, monkeypatch):
    class ReachedRange(Exception):
        pass

    context = GenerationContext(
        statement="context statement", range_description="complete range\n\n【nested】\nkept",
        output_description="answer", std_source="real std", std_for_prompt="std excerpt", lang="cpp",
    )
    monkeypatch.setattr(agent, "_extract_range_plain", lambda *args: pytest.fail("must not parse task"))
    monkeypatch.setattr(agent.job_store, "add_progress", lambda *args: None)

    def range_stage(job, directory, statement, description, std, *args, **kwargs):
        assert statement == context.statement
        assert description == context.range_description
        assert std == context.std_source
        raise ReachedRange

    monkeypatch.setattr(agent, "_run_range_only_agent", range_stage)
    with pytest.raises(ReachedRange):
        agent.run_gen_agent(SimpleNamespace(), tmp_path, "unrelated rendered task", "array", None, None, None,
                            context=context)
