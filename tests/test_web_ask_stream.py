import json

import httpx
import pytest
from openai import OpenAI

from server.web.ask_transport import AskInterrupted, AskRequest, OpenAIAskTransport


def _frame(event_type, **fields):
    data = json.dumps({"type": event_type, **fields}, ensure_ascii=False)
    return f"event: {event_type}\ndata: {data}\n\n".encode()


@pytest.mark.parametrize("ending", ["completed", "failed", "incomplete", "eof"])
def test_official_sdk_yields_first_delta_before_the_rest_of_the_response(ending):
    consumed = []
    requests = []

    class Frames(httpx.SyncByteStream):
        def __iter__(self):
            consumed.append("first")
            yield _frame("response.output_text.delta", delta="第一段")
            consumed.append("second")
            yield _frame("response.output_text.delta", delta="第二段")
            if ending != "eof":
                yield _frame("response." + ending, response={
                    "status": ending, "usage": {"input_tokens": 6, "output_tokens": 2, "total_tokens": 8}})

        def close(self):
            consumed.append("closed")

    def endpoint(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Frames())

    with OpenAI(api_key="test", base_url="https://fixture.test/v1", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(endpoint))) as client:
        work = AskRequest("fixture", 512, "instructions", "projection")
        answer = OpenAIAskTransport(client)(work)
        assert next(answer) == "第一段" and consumed == ["first"]
        assert next(answer) == "第二段"
        with pytest.raises(StopIteration if ending == "completed" else AskInterrupted) as stopped:
            next(answer)
        if ending != "completed":
            assert stopped.value.code == {"failed": "ASK_PROVIDER_FAILED", "incomplete": "ASK_INCOMPLETE",
                                          "eof": "ASK_INTERRUPTED"}[ending]
        assert work.usage.known() == ({} if ending == "eof" else {"input_tokens": 6, "output_tokens": 2, "total_tokens": 8})
    assert consumed == ["first", "second", "closed"]
    assert requests == [{"model": "fixture", "instructions": "instructions", "input": "projection",
                         "max_output_tokens": 512, "tools": [], "store": False, "stream": True}]
