"""Rule-based Ask intent classification."""
from server.web.ask_intent import classify_ask_intent, continuation_intent
from server.web.stage_dossier import detect_intent, stage_index


def test_continuation_matches_legacy_detect_intent():
    cases = [
        ("校验器是什么", None),
        ("怎么写生成器？", None),
        ("这个方案怎么样", None),
        ("继续写生成器", "generator"),
        ("不要打包，继续写生成器", "generator"),
        ("继续", "next"),
        ("然后呢", "next"),
        ("重新打包", "pack"),
        ("开始造数", "plan"),
        ("可以开始了", "plan"),
        ("先别继续", None),
        ("不要继续", None),
    ]
    for question, expected in cases:
        assert continuation_intent(question) == expected, question
        assert detect_intent(question) == expected, question


def test_classify_maps_common_dialogue_intents():
    assert classify_ask_intent("校验器是什么").name == "qa"
    assert classify_ask_intent("开始造数").name == "start_plan"
    assert classify_ask_intent("出方案").name == "start_plan"
    assert classify_ask_intent("继续").name == "resume_stage"
    assert classify_ask_intent("继续").target_stage == "next"
    assert classify_ask_intent("帮我改输入说明，补上 T 的范围").name == "edit_materials"
    assert classify_ask_intent("帮我改输入说明，补上 T 的范围").fields == ("input_description",)
    draft = classify_ask_intent("比较一下边界多一点还是随机多一点的方案")
    assert draft.name in {"plan_draft", "qa", "unknown", "clarify"}


def test_classify_status_download_error_clarify_and_standard():
    assert classify_ask_intent("现在缺什么").name == "status"
    assert classify_ask_intent("到哪一步了").name == "status"
    assert classify_ask_intent("有哪些数据包版本").name == "list_packs"
    assert classify_ask_intent("列出本会话所有 zip").name == "list_packs"
    assert classify_ask_intent("本会话的数据包").name == "list_packs"
    assert classify_ask_intent("数据包在哪下载").name == "download_pack"
    assert classify_ask_intent("给我历史 zip").name == "download_pack"
    assert classify_ask_intent("导出题面 markdown").name == "export_markdown"
    assert classify_ask_intent("下载 md").name == "export_markdown"
    assert classify_ask_intent("导出 statement.md").name == "export_markdown"
    assert classify_ask_intent("为什么打包失败").name == "explain_error"
    assert classify_ask_intent("报错是什么意思").name == "explain_error"
    assert classify_ask_intent("给我几个选项").name == "clarify"
    assert classify_ask_intent("帮我改一下标程").name == "edit_standard"
    assert classify_ask_intent("写一下标程").name == "edit_standard"
    assert classify_ask_intent("先别继续").name in {"qa", "unknown"}


def test_bare_continue_hint_uses_open_stage_when_present():
    index = stage_index(
        materials={
            "statement": "题",
            "input_description": "",
            "output_description": "",
            "standard_source": "print(1)",
            "generator_source": "print(1)\n",
            "validator_source": "",
            "language": "python",
        },
        revision=1,
        question="继续",
        plan={"groups": 20, "goal": "生成 20 组，边界 8 组、随机 8 组、压力 4 组。", "contract_ok": True},
        auto_fill=True,
    )
    hint = classify_ask_intent("继续", stage=index)
    assert hint.name == "resume_stage"
    assert hint.target_stage == index["open"] == "validator"
    # Gate contract stays "next"; apply_intent resolves the open stage.
    assert continuation_intent("继续") == "next"

    status = classify_ask_intent("还差什么", stage=index)
    assert status.name == "status"
    assert status.target_stage == "validator"
