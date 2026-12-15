import json

import pytest

from server.web.auto_programs import SYSTEM_GEN, SYSTEM_VAL, _complete
from server.web.chat_stream import ChatStreamInterrupted
from server.web.model_usage import TokenUsage
from server.web.workflow.planning import Policy


def test_program_prompts_follow_the_contest_generator_gates():
    assert "stdout 只能是测例输入" in SYSTEM_GEN
    assert SYSTEM_GEN.index('#include "testlib.h"') < SYSTEM_GEN.index("#include <bits/stdc++.h>")
    assert "rnd.perm" in SYSTEM_GEN and "random_shuffle" in SYSTEM_GEN
    assert "ensuref" in SYSTEM_VAL
    assert "registerGen" in SYSTEM_GEN
    assert "uni=min" in SYSTEM_GEN
    assert "inf.strict = false" in SYSTEM_VAL
    assert "while (!inf.seekEof())" in SYSTEM_VAL
    assert "skipBlanks" in SYSTEM_VAL


def test_truncated_program_json_is_continued_from_the_cut(monkeypatch):
    calls = []

    def fake(client, model, max_tokens, system, user, usage, json_object=False):
        calls.append((max_tokens, json_object, "结尾如下" in user))
        if len(calls) == 1:
            yield '{"generator_source":"#include <cstdio>\\nint main(){'
            raise ChatStreamInterrupted("length")
        yield 'return 0;\\n}\\n"}'

    monkeypatch.setattr("server.web.auto_programs.chat_text", fake)
    policy = Policy("vendor/model", 12_000, personal=True)
    raw = _complete(object(), policy, "system", "materials", TokenUsage())
    assert json.loads(raw)["generator_source"] == "#include <cstdio>\nint main(){return 0;\n}\n"
    assert calls == [(12_000, True, False), (12_000, False, True)]


def test_continuation_does_not_repeat_the_already_written_tail(monkeypatch):
    calls = []

    def fake(client, model, max_tokens, system, user, usage, json_object=False):
        calls.append(json_object)
        if len(calls) == 1:
            yield '{"validator_source":"int main(){return 0;'
            raise ChatStreamInterrupted("length")
        yield 'int main(){return 0;}"}'

    monkeypatch.setattr("server.web.auto_programs.chat_text", fake)
    raw = _complete(object(), Policy("vendor/model", 10_000, personal=True), "system", "materials", TokenUsage())
    assert json.loads(raw)["validator_source"] == "int main(){return 0;}"


def test_closed_json_is_kept_when_the_limit_is_hit_after_it(monkeypatch):
    calls = []

    def fake(client, model, max_tokens, system, user, usage, json_object=False):
        calls.append(1)
        yield '{"generator_source":"print(1)\\n"}'
        raise ChatStreamInterrupted("length")

    monkeypatch.setattr("server.web.auto_programs.chat_text", fake)
    raw = _complete(object(), Policy("vendor/model", 10_000, personal=True), "system", "materials", TokenUsage())
    assert json.loads(raw)["generator_source"] == "print(1)\n"
    assert calls == [1]


def test_still_open_after_continuations_reports_length(monkeypatch):
    def fake(client, model, max_tokens, system, user, usage, json_object=False):
        yield '{"generator_source":"int '
        raise ChatStreamInterrupted("length")

    monkeypatch.setattr("server.web.auto_programs.chat_text", fake)
    with pytest.raises(ChatStreamInterrupted) as caught:
        _complete(object(), Policy("vendor/model", 10_000, personal=True), "system", "materials", TokenUsage())
    assert caught.value.reason == "length"


def test_length_without_json_start_does_not_continue(monkeypatch):
    calls = []

    def fake(client, model, max_tokens, system, user, usage, json_object=False):
        calls.append("结尾如下" in user)
        yield "未"
        raise ChatStreamInterrupted("length")

    monkeypatch.setattr("server.web.auto_programs.chat_text", fake)
    with pytest.raises(ChatStreamInterrupted) as caught:
        _complete(object(), Policy("vendor/model", 10_000, personal=True), "system", "materials", TokenUsage())
    assert caught.value.reason == "length"
    assert calls == [False]


def test_json_buried_in_thinking_is_salvaged(monkeypatch):
    from server.web.chat_stream import THINK_MARK

    def fake(client, model, max_tokens, system, user, usage, json_object=False):
        yield THINK_MARK + '草稿如下 {"generator_source":"print(1)\\n"} 结束'
        raise ChatStreamInterrupted("length")

    monkeypatch.setattr("server.web.auto_programs.chat_text", fake)
    raw = _complete(object(), Policy("vendor/model", 10_000, personal=True), "system", "materials", TokenUsage())
    assert json.loads(raw)["generator_source"] == "print(1)\n"
