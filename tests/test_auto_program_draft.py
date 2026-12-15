from server.web.auto_programs import live_source


def test_live_source_reads_partial_json_string():
    raw = '{"generator_source":"#include \\"testlib.h\\"\\nint main() {\\n'
    assert live_source(raw, "generator_source") == '#include "testlib.h"\nint main() {\n'


def test_live_source_returns_none_before_field():
    assert live_source('{"generator_source"', "generator_source") is None
    assert live_source("still thinking", "generator_source") is None


def test_live_source_handles_closed_string():
    raw = '{"generator_source":"print(1)\\n","other":1}'
    assert live_source(raw, "generator_source") == "print(1)\n"
