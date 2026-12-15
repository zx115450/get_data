from server.web.chat_stream import ANSWER_MARK, THINK_MARK, _ThinkTags, answer_text, think_text


def test_think_tags_stay_out_of_the_answer():
    tags = _ThinkTags()
    assert tags.feed("先") == [("text", "先")]
    pieces = tags.feed("<thi") + tags.feed("nk>推理</think>答案")
    assert ("think", "推理") in pieces
    assert ("text", "答案") in pieces
    assert answer_text(THINK_MARK + "隐藏") == ""
    assert answer_text(ANSWER_MARK + "可见") == "可见"
    assert answer_text("普通") == "普通"
    assert think_text(THINK_MARK + "推理中") == "推理中"
    assert think_text(ANSWER_MARK + "可见") == ""
