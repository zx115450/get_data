import json

import httpx
import pytest
from openai import OpenAI

from server.web.planning_transport import OpenAIPlanningTransport
from server.web.workflow.planning import ModelReply, Policy
from server.web.workflow.planning_draft import DraftProgress


def _frame(kind, **data):
    payload = json.dumps({"type": kind, **data}, ensure_ascii=False)
    return f"event: {kind}\ndata: {payload}\n\n".encode()


@pytest.mark.parametrize("ending", ["completed", "incomplete", "failed", "error", "eof", "disconnect"])
def test_stream_publishes_each_prefix_before_reading_ahead_and_respects_terminal(ending):
    calls = []
    prefixes = []
    closed = []
    final_text = '{"kind":"blocked","questions":["最终问题"]}'

    class Frames(httpx.SyncByteStream):
        def __iter__(self):
            yield _frame("response.output_text.delta", delta='{"kind":')
            assert prefixes == ['{"kind":']
            yield _frame("response.output_text.delta", delta='"plan"')
            assert prefixes == ['{"kind":', '{"kind":"plan"']
            if ending == "disconnect":
                raise httpx.ReadError("lost connection")
            if ending == "error":
                yield _frame("error", message="stream failed")
            elif ending != "eof":
                yield _frame("response." + ending, response={
                    "status": ending, "usage": {"input_tokens": 23, "output_tokens": 7, "total_tokens": 30},
                    "output": [{"type": "message", "role": "assistant", "id": "msg-fixture",
                                "content": [{"type": "output_text", "text": final_text}]}],
                })

        def close(self):
            closed.append(True)

    def endpoint(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Frames())

    with OpenAI(api_key="fixture", base_url="https://fixture.test/v1", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(endpoint))) as client:
        transport = OpenAIPlanningTransport(client)
        args = Policy("fixture", 256), "system", "data", prefixes.append
        if ending in {"eof", "error", "disconnect"}:
            with pytest.raises(httpx.ReadError if ending == "disconnect" else RuntimeError):
                transport.stream(*args)
        else:
            assert transport.stream(*args) == ModelReply(final_text if ending == "completed" else "", 23, 7, 30)
    assert calls == [{"model": "fixture", "input": "data", "instructions": "system",
                      "max_output_tokens": 256, "text": {"format": {"type": "json_object"}},
                      "tools": [], "store": False, "stream": True}]
    assert closed == [True]


def test_progress_waits_for_complete_numbers_and_only_projects_authorized_allocation():
    published = []
    progress = DraftProgress({"total_files": 15, "coverage": ["boundary", "small"]}, published.append)
    prefix = '{"kind":"plan","private":"do not display","allocation":{"total_files":1'
    progress(prefix)
    assert not published
    prefix += "5,"
    progress(prefix)
    assert published[-1].model_dump() == {"total_files": 15, "allocations": []}
    prefix += '"allocations":[{"category":"boundary","count":1'
    progress(prefix)
    assert len(published) == 1
    prefix += "0},"
    progress(prefix)
    first_row = {"category": "boundary", "count": 10}
    assert published[-1].model_dump() == {"total_files": 15, "allocations": [first_row]}
    prefix += '{"category":"small","count":5}]}'
    progress(prefix)
    prefix += ',"evidence":{"n":{"quote":"private source"}},"remarks":["incomplete remarks"]}'
    progress(prefix)
    assert [item.model_dump() for item in published] == [
        {"total_files": 15, "allocations": []},
        {"total_files": 15, "allocations": [first_row]},
        {"total_files": 15, "allocations": [first_row, {"category": "small", "count": 5}]},
    ]


@pytest.mark.parametrize(("kind", "counts"), [
    ("blocked", [("small", 15)]),
    ("plan", [("stress", 12)]),
    ("plan", [("small", 3), ("small", 12)]),
    ("plan", [("boundary", 10), ("small", 6)]),
])
def test_inapplicable_or_out_of_scope_allocations_are_not_published(kind, counts):
    updates = []
    progress = DraftProgress({"total_files": 15, "coverage": ["small", "boundary"]}, updates.append)
    progress(json.dumps({"kind": kind, "allocation": {"total_files": 15, "allocations": [
        {"category": category, "count": count} for category, count in counts]}}, ensure_ascii=False))
    assert not updates


def test_rows_can_precede_total_but_explicit_conflicting_total_is_rejected():
    updates = []
    progress = DraftProgress({"total_files": 15, "coverage": ["small"]}, updates.append)
    row = {"category": "small", "count": 3}
    progress(json.dumps({"kind": "plan", "allocation": {"allocations": [row], "total_files": 14}}))
    assert not updates
    progress = DraftProgress({"total_files": 15, "coverage": ["small"]}, updates.append)
    prefix = '{"kind":"plan","allocation":{"allocations":[' + json.dumps(row) + "]"
    progress(prefix)
    assert [item.model_dump() for item in updates] == [{"allocations": [row]}]
    progress(prefix + ',"total_files":15}}')
    assert updates[-1].model_dump() == {"total_files": 15, "allocations": [row]}
