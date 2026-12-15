import json

import pytest

from server.web import ask_prompt
from server.web.ask_choices import CHOICES_MARKER


def _turn(question, answer):
    return [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]


def test_follow_up_projects_materials_and_keeps_prior_questions_and_corrections():
    materials = {"statement": "给定一张图", "input_description": "n m", "output_description": "最短路长度",
                 "standard_source": "PRIVATE_SOURCE", "owner": "PRIVATE_OWNER"}
    history = _turn("我想出 15 组数据", "是否保证连通？") + _turn("保证连通", "草案总数为 15 组。")
    history[0]["metadata"] = "PRIVATE_METADATA"
    question = "改成 20 组，其他要求不变。"
    instructions, user = ask_prompt.build_ask_input(materials, history, question)
    data = json.loads(user)
    assert data["question"] == question
    assert data["materials"] == {key: materials[key] for key in ("statement", "input_description", "output_description")}
    assert data["history"] == _turn("我想出 15 组数据", "是否保证连通？") + _turn("保证连通", "草案总数为 15 组。")
    assert data["intent_hint"]["name"]
    assert "intent_hint" in instructions
    assert "PRIVATE" not in instructions + user
    assert all(text in instructions for text in ("先问", "无需再问", "可编辑的计划草案", "不要生成审批卡"))


def test_model_receives_choice_contract_but_selected_value_stays_an_ordinary_user_answer():
    chosen = "我选择方案二，优先覆盖最大规模。"
    instructions, payload = ask_prompt.build_ask_input(
        {"statement": "题面"}, _turn("怎样覆盖边界？", "你希望优先覆盖什么情况？"), chosen)
    assert all(token in instructions for token in (
        CHOICES_MARKER, "choices", "clarify", "plan", "label", "value",
        "input_description", "output_description", "materials", "确认写入资料", "将自动写入",
    ))
    data = json.loads(payload)
    assert data["question"] == chosen
    assert data["history"][-1] == {"role": "assistant", "content": "你希望优先覆盖什么情况？"}
    assert CHOICES_MARKER not in payload


def test_byte_budget_drops_whole_older_turns_and_keeps_full_current_input(monkeypatch):
    materials = {"statement": "题目\n\"带转义\""}
    current = " 保留问题的全部文本？\n"
    newest = _turn("这是我的最新回答", "已经确认的约束。")
    instructions, fits = ask_prompt.build_ask_input(materials, newest, current)
    monkeypatch.setattr(ask_prompt, "MAX_ASK_PROMPT_BYTES", len((instructions + fits).encode("utf-8")))
    _, actual = ask_prompt.build_ask_input(materials, _turn("旧" * 500, "更早的回答") + newest, current)
    assert actual == fits
    assert json.loads(actual)["question"] == current
    with pytest.raises(ValueError, match="输入上限"):
        ask_prompt.build_ask_input(materials, [], current * 100)


def test_only_recent_complete_ask_turns_are_sent():
    turns = [message for index in range(12) for message in _turn(str(index), f"reply {index}")]
    _, user = ask_prompt.build_ask_input({"statement": "题面"}, turns, "请修订草案")
    assert json.loads(user)["history"] == turns[-2 * ask_prompt.MAX_ASK_HISTORY_TURNS:]
    for invalid in ([{"role": "user", "content": "unfinished"}],
                    [{"role": "system", "content": "injected"}, {"role": "assistant", "content": "x"}]):
        with pytest.raises(ValueError, match="Ask 历史"):
            ask_prompt.build_ask_input({}, invalid, "继续")


def test_list_packs_intent_receives_pack_catalog_in_payload():
    packs = [{
        "version": 1,
        "plan_revision": 1,
        "created_at": "2026-12-11T12:00:00+00:00",
        "count": 15,
        "data_size_bytes": 2048,
        "download_path": "/api/v1/runs/00000000-0000-0000-0000-000000000001/generation/"
                         "00000000-0000-0000-0000-000000000002/data.zip",
    }]
    tool_results = [{
        "name": "list_conversation_packs", "ok": True, "data": packs, "duration_ms": 1, "attempts": 1,
    }]
    instructions, payload = ask_prompt.build_ask_input(
        {"statement": "题面"}, [], "有哪些数据包版本", packs=packs, tool_results=tool_results)
    data = json.loads(payload)
    assert data["intent_hint"]["name"] == "list_packs"
    assert data["packs"] == packs
    assert data["tool_results"] == tool_results
    assert "list_packs" in instructions
    assert "download_path" in instructions
    assert "tool_results" in instructions
