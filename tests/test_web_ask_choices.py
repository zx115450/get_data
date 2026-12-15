import json

import pytest

from server.web.ask_choices import CHOICES_MARKER, MAX_CHOICES_BYTES, AskChoiceStream


BODY = "请确认边界覆盖的重点。"
OPTIONS = [{"label": "最小值", "value": "优先覆盖最小合法输入。"},
           {"label": "最大值", "value": "优先覆盖最大合法输入。"}]


def _block(purpose="clarify", options=None):
    return {"type": "choices", "purpose": purpose, "options": OPTIONS if options is None else options}


def _json(block):
    return json.dumps(block, ensure_ascii=False)


@pytest.mark.parametrize("purpose", ["clarify", "plan"])
def test_streams_text_immediately_and_hides_footer_at_every_marker_cut(purpose):
    block = _block(purpose)
    for cut in range(len(CHOICES_MARKER) + 1):
        stream = AskChoiceStream()
        assert stream.feed(BODY + CHOICES_MARKER[:cut]) == BODY
        assert stream.feed(CHOICES_MARKER[cut:]) == ""
        for character in _json(block):
            assert stream.feed(character) == ""
        pending, choice = stream.finish()
        assert pending == ""
        assert choice.model_dump(exclude_none=True) == block


def test_start_purpose_accepts_exactly_one_goal_option():
    block = _block("start", options=[{"label": "开始规划", "value": "生成 20 组，覆盖边界与压力。"}])
    stream = AskChoiceStream()
    assert stream.feed(BODY + CHOICES_MARKER + _json(block)) == BODY
    pending, choice = stream.finish()
    assert pending == "" and choice.model_dump(exclude_none=True) == block


def test_plain_text_with_json_and_a_partial_marker_round_trips_exactly():
    body = '普通回复\n{"purpose":"plan","options":[]} <|ask_chX\n' + CHOICES_MARKER[:-1]
    stream = AskChoiceStream()
    emitted = "".join(stream.feed(token) for token in body)
    pending, choice = stream.finish()
    assert emitted + pending == body
    assert choice is None


@pytest.mark.parametrize("footer", [
    "",
    '{"type":"choices","purpose":"plan",',
    _json(_block()) + "\n更多正文",
    _json(_block()) + CHOICES_MARKER + _json(_block()),
    _json({**_block(), "purpose": "approve"}),
    _json({**_block(), "type": "text"}),
    _json(_block(options=OPTIONS[:1])),
    _json(_block("start", options=OPTIONS)),
    _json(_block(options=[{"label": f"选项{i}", "value": str(i)} for i in range(5)])),
    _json(_block(options=[OPTIONS[0], {"label": " " + OPTIONS[0]["label"] + " ", "value": "另一值"}])),
    _json(_block(options=[{"label": "短", "value": "LOW"}, {"label": "长", "value": " low "}])),
    _json(_block(options=[OPTIONS[0], {"label": " ", "value": "缺标签"}])),
    _json(_block(options=[OPTIONS[0], {"label": "标签", "value": " "}])),
    _json(_block(options=[OPTIONS[0], {"label": "字" * 81, "value": "值"}])),
    _json(_block(options=[OPTIONS[0], {"label": "标签", "value": "a" * 8001}])),
], ids=["empty", "truncated", "trailing-text", "second-block", "unknown-purpose", "wrong-type",
        "one-option", "start-two-options", "five-options", "duplicate-label", "duplicate-value",
        "blank-label", "blank-value", "label-too-long", "value-too-long"])
def test_malformed_or_inapplicable_choice_metadata_degrades_to_body_only(footer):
    stream = AskChoiceStream()
    assert stream.feed(BODY + CHOICES_MARKER + footer) == BODY
    assert stream.finish() == ("", None)


def test_resume_purpose_accepts_exactly_one_stage():
    block = _block("resume", options=[{"label": "继续写生成器", "value": "generator"}])
    stream = AskChoiceStream()
    assert stream.feed(BODY + CHOICES_MARKER + _json(block)) == BODY
    pending, choice = stream.finish()
    assert pending == "" and choice.model_dump(exclude_none=True) == block
    for value in ("plan", "approve", "codegen"):
        broken = AskChoiceStream()
        assert broken.feed(BODY + CHOICES_MARKER + _json(_block("resume", options=[{"label": "继续", "value": value}]))) == BODY
        assert broken.finish() == ("", None)


def test_statement_purpose_accepts_one_replacement():
    block = _block("statement", options=[{"label": "写入题面", "value": "给定序列 $a_i$，求最大值。"}])
    stream = AskChoiceStream()
    assert stream.feed(BODY + CHOICES_MARKER + _json(block)) == BODY
    pending, choice = stream.finish()
    assert pending == ""
    assert choice is not None
    assert choice.model_dump() == {
        **block,
        "options": [{**block["options"][0], "field": "statement"}],
    }


def test_input_and_output_description_purposes_accept_one_replacement_each():
    for purpose, label in (
        ("input_description", "写入输入说明"),
        ("output_description", "写入输出说明"),
    ):
        block = _block(purpose, options=[{"label": label, "value": "一行一个整数 n。"}])
        stream = AskChoiceStream()
        assert stream.feed(BODY + CHOICES_MARKER + _json(block)) == BODY
        pending, choice = stream.finish()
        assert pending == "" and choice is not None
        assert choice.purpose == purpose
        assert choice.options[0].field == purpose


def test_materials_purpose_accepts_multiple_fields():
    block = {
        "type": "choices",
        "purpose": "materials",
        "options": [
            {"label": "写入输入说明", "value": "输入：整数 n。", "field": "input_description"},
            {"label": "写入输出说明", "value": "输出：一个整数。", "field": "output_description"},
        ],
    }
    stream = AskChoiceStream()
    assert stream.feed(BODY + CHOICES_MARKER + _json(block)) == BODY
    pending, choice = stream.finish()
    assert pending == "" and choice.model_dump() == block


def test_oversized_multibyte_footer_is_discarded_even_with_valid_individual_options():
    footer = _json(_block(options=[{"label": f"项{i}", "value": "甲" * 7000} for i in range(4)]))
    assert len(footer) < MAX_CHOICES_BYTES < len(footer.encode())
    stream = AskChoiceStream()
    assert stream.feed(BODY + CHOICES_MARKER + footer[:3000]) == BODY
    assert stream.feed(footer[3000:]) == ""
    assert stream.finish() == ("", None)
