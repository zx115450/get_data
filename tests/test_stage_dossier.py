"""Chat continuation uses the stored materials index, and missing pieces stay in the reply."""
from server.web.schemas import ChoicesBlock
from server.web.stage_dossier import (
    ASKS, apply_intent, concrete_goal, detect_intent, stage_index,
)


def _materials(**extra):
    base = {
        "statement": "给定一个整数 n。",
        "input_description": "一行一个整数。",
        "output_description": "输出 n。",
        "standard_source": "print(int(input()))\n",
        "generator_source": "",
        "validator_source": "",
        "language": "python",
    }
    base.update(extra)
    return base


def _index(**kwargs):
    materials = kwargs.pop("materials", _materials())
    return stage_index(materials=materials, revision=kwargs.pop("revision", 3), question=kwargs.pop("question", "继续"),
                       **kwargs)


def _plan(goal="生成 20 组，边界 8 组、随机 8 组、压力 4 组。"):
    return {"groups": 20, "goal": goal, "contract_ok": True}


def test_questions_about_a_stage_are_not_continuation_requests():
    assert detect_intent("校验器是什么") is None
    assert detect_intent("怎么写生成器？") is None
    assert detect_intent("这个方案怎么样") is None
    assert detect_intent("继续写生成器") == "generator"
    assert detect_intent("不要打包，继续写生成器") == "generator"
    assert detect_intent("继续") == "next"
    assert detect_intent("重新打包") == "pack"
    assert detect_intent("开始造数") == "plan"
    assert concrete_goal("继续") is False
    assert concrete_goal("做 20 组，覆盖边界和压力") is True


def test_missing_plan_is_explained_in_the_reply_and_does_not_start_work():
    index = _index(question="继续打包", auto_fill=True)
    reply, choices = apply_intent("继续打包", "可以，我来打包。", None, index)
    assert choices is None
    assert ASKS["plan"] in reply
    assert "资料 V3 的题面" in reply
    assert "print(" not in reply


def test_validator_continues_from_the_saved_generator_and_plan():
    index = _index(
        question="继续写校验器",
        materials=_materials(generator_source="print(1)\n"),
        plan=_plan(), auto_fill=True,
    )
    assert index["open"] == "validator"
    assert index["present"]["generator"] is True
    assert index["present"]["validator"] is False
    reply, choices = apply_intent("继续写校验器", "好。", None, index)
    assert choices is not None and choices.purpose == "resume" and choices.options[0].value == "validator"
    assert "已有生成器" in reply and "已批准方案（20 组）" in reply
    assert "print(1)" not in reply


def test_bare_continue_reuses_finished_stages_and_stops_when_nothing_is_open():
    partial = _index(question="继续", materials=_materials(generator_source="print(1)\n"), plan=_plan(), auto_fill=True)
    _, validator = apply_intent("继续", "接着做。", None, partial)
    assert validator is not None and validator.options[0].value == "validator"

    done = _index(
        question="继续",
        materials=_materials(generator_source="print(1)\n", validator_source="raise SystemExit(0)\n"),
        plan=_plan(), pack_done=True,
    )
    reply, choices = apply_intent("继续", "都完成了。", None, done)
    assert choices is None and "重写生成器" in reply


def test_rewrite_does_not_skip_a_finished_stage_and_needs_a_model_when_sources_exist():
    ready = _index(
        question="重写校验器",
        materials=_materials(generator_source="print(1)\n", validator_source="raise SystemExit(0)\n"),
        plan=_plan(), auto_fill=True,
    )
    _, choices = apply_intent("重写校验器", "好。", None, ready)
    assert choices is not None and choices.options[0].value == "validator"

    blocked = _index(
        question="重写生成器",
        materials=_materials(generator_source="print(1)\n", validator_source="raise SystemExit(0)\n"),
        plan=_plan(), auto_fill=False,
    )
    reply, choices = apply_intent("重写生成器", "好。", None, blocked)
    assert choices is None and ASKS["model"] in reply


def test_busy_conversation_keeps_the_reply_and_drops_the_action():
    index = _index(question="继续打包", plan=_plan(), busy=True, materials=_materials(
        generator_source="print(1)\n", validator_source="raise SystemExit(0)\n"))
    start = ChoicesBlock.model_validate({"type": "choices", "purpose": "start", "options": [
        {"label": "开始规划", "value": "生成 20 组，覆盖边界。"}]})
    reply, choices = apply_intent("继续打包", "现在开始。", start, index)
    assert choices is None and "进行中" in reply


def test_model_resume_is_rejected_when_the_indexed_materials_are_missing():
    index = _index(question="看看进度", auto_fill=False)
    resume = ChoicesBlock.model_validate({"type": "choices", "purpose": "resume", "options": [
        {"label": "继续打包", "value": "pack"}]})
    reply, choices = apply_intent("看看进度", "我来打包。", resume, index)
    assert choices is None and ASKS["plan"] in reply


def test_stage_index_hides_source_text():
    index = _index(materials=_materials(standard_source="SECRET_SOURCE", generator_source="SECRET_GEN\n"), plan=_plan())
    assert "SECRET" not in str(index)
    assert index["present"]["standard"] is True and index["present"]["generator"] is True
