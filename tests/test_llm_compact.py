"""agent/llm.py：compact_messages 压缩行为。"""
from __future__ import annotations

import json
from copy import deepcopy
from unittest.mock import Mock

import httpx
import pytest
from openai import OpenAI
from openai.types.chat import ChatCompletion

from agent import llm
from agent.llm import compact_messages


def _write_tc(name: str, content: str, tc_id: str = "1"):
    return {
        "id": tc_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps({"content": content}, ensure_ascii=False),
        },
    }


def test_compact_stubs_large_write_gen_args():
    big = "int main(){" + ("x" * 800) + "}"
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [_write_tc("write_gen", big)],
        },
        {"role": "tool", "tool_call_id": "1", "content": "OK: wrote gen.cpp"},
    ]
    compact_messages(messages)
    args = json.loads(messages[2]["tool_calls"][0]["function"]["arguments"])
    assert "__OMITTED_SOURCE__" in args["content"]
    assert "gen.cpp" in args["content"]


def test_compact_truncates_tool_result_by_limit():
    messages = [
        {"role": "system", "content": "sys"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "r1",
                    "type": "function",
                    "function": {"name": "run_gen", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "r1", "content": "line\n" * 500},
    ]
    compact_messages(messages)
    # run_gen limit=400
    assert len(messages[2]["content"]) <= 450


def test_compact_write_tool_result_to_stub():
    messages = [
        {"role": "assistant", "content": "", "tool_calls": [_write_tc("write_validate", "code", "v1")]},
        {
            "role": "tool",
            "tool_call_id": "v1",
            "content": "OK: wrote validator.cpp\n" + ("detail\n" * 50),
        },
    ]
    compact_messages(messages)
    assert messages[1]["content"].startswith("[write_validate]")


@pytest.mark.parametrize(("tool", "raw"), [
    ("write_gen", "null"), ("write_gen", "123"), ("write_gen", '["content"]'),
    ("write_gen", '{"content":123}'), ("run_std", '{"input_text":123}'),
])
def test_next_request_preserves_tool_error_and_valid_sibling(monkeypatch, tool, raw):
    tool_calls = [
        {"id": "bad", "type": "function", "function": {"name": tool, "arguments": raw}},
        {"id": "good", "type": "function", "function": {"name": "read_range", "arguments": "{}"}},
    ]

    def completion(message, reason):
        return ChatCompletion.model_validate({
            "id": "test", "created": 1, "object": "chat.completion", "model": "test",
            "choices": [{"index": 0, "finish_reason": reason, "message": {"role": "assistant", **message}}],
        })

    client = Mock()
    client.chat.completions.create.side_effect = [
        completion({"content": None, "tool_calls": tool_calls}, "tool_calls"),
        completion({"content": "收到"}, "stop"),
    ]
    monkeypatch.setattr(llm, "_chat_client", lambda: client)
    messages = [{"role": "user", "content": "检查方案"}]
    actions = llm.chat(messages, [])
    assert [action.tool_call_id for action in actions] == ["bad", "good"]
    if not isinstance(json.loads(raw), dict):
        assert actions[0].args["_args_parse_failed"] is True
    assert actions[1].args == {}
    messages.extend([
        {"role": "tool", "tool_call_id": "bad", "content": "ERROR: invalid arguments"},
        {"role": "tool", "tool_call_id": "good", "content": "range available"},
    ])
    assert llm.chat(messages, []) == []
    sent = client.chat.completions.create.call_args.kwargs["messages"]
    assert [entry["id"] for entry in sent[1]["tool_calls"]] == ["bad", "good"]
    assert sent[1]["tool_calls"][0]["function"]["arguments"] == raw
    assert sent[2]["tool_call_id"] == "bad" and "ERROR" in sent[2]["content"]
    assert sent[3] == {"role": "tool", "tool_call_id": "good", "content": "range available"}


def test_long_chat_folds_only_older_turns_in_the_outbound_request(monkeypatch):
    messages = [{"role": "user", "content": "调试"}]
    readback = "// generator\n" * 150
    diagnostic = "ERROR: compilation failed\n" + "compiler detail\n" * 60 + "gen.cpp:42: missing declaration"
    for turn in range(8):
        read_id, write_id = f"read-{turn}", f"write-{turn}"
        messages.extend([
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": read_id, "type": "function", "function": {"name": "read_file", "arguments": '{"path":"gen.cpp"}'}},
                _write_tc("write_gen", "source", write_id),
            ]},
            {"role": "tool", "tool_call_id": read_id, "content": readback},
            {"role": "tool", "tool_call_id": write_id, "content": diagnostic},
        ])
    original = deepcopy(messages)
    sent = []

    def receive(request):
        sent.extend(json.loads(request.content)["messages"])
        return httpx.Response(200, json={
            "id": "test", "created": 1, "object": "chat.completion", "model": "test",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "修复"}}],
        })

    schemas = [{"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
               for name in ("read_file", "write_gen")]
    with OpenAI(api_key="fixture", base_url="https://fixture.test/v1",
                http_client=httpx.Client(transport=httpx.MockTransport(receive))) as client:
        monkeypatch.setattr(llm, "_chat_client", lambda: client)
        assert llm.chat(messages, schemas) == []
    for turn in range(8):
        assistant, read, write = sent[1 + 3 * turn:4 + 3 * turn]
        assert [tc["id"] for tc in assistant["tool_calls"]] == [read["tool_call_id"], write["tool_call_id"]]
        if turn < 2:
            assert read["content"].startswith("[step result]")
        else:
            assert read["content"] == readback
        assert write["content"].endswith("gen.cpp:42: missing declaration")
    assert messages[:-1] == original
