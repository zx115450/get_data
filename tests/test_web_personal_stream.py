import json

import httpx
import pytest
from openai import OpenAI

from server.web.chat_stream import ChatStreamInterrupted
from server.web.planning_transport import OpenAIPlanningTransport
from server.web.workflow.planning import ModelReply, Policy


@pytest.mark.parametrize("ending", ["stop", "length", "eof", "disconnect"])
def test_personal_plan_stream_has_live_prefixes_and_keeps_usage_on_incomplete_calls(ending):
    received = []
    requests = []
    closed = []
    policy = Policy("vendor/model", 550, personal=True)
    part = '{"kind":"blocked","questions":'
    rest = '["确认边界。"]}'

    def chunk(choices, **fields):
        return ("data: " + json.dumps({"choices": choices, **fields}) + "\n\n").encode()

    class Frames(httpx.SyncByteStream):
        def __iter__(self):
            yield chunk([{"index": 0, "delta": {"content": part}, "finish_reason": None}])
            assert received == [part]
            yield chunk([{"index": 0, "delta": {"content": rest}, "finish_reason": None}])
            assert received == [part, part + rest]
            if ending in ("stop", "length"):
                yield chunk([{"index": 0, "delta": {}, "finish_reason": ending}])
            # Some gateways provide cumulative snapshots, followed by a usage-only chunk.
            yield chunk([], usage={"prompt_tokens": 18, "completion_tokens": 2})
            yield chunk([], usage={"total_tokens": 25, "completion_tokens": 7})
            if ending == "disconnect":
                raise httpx.ReadError("upstream closed")
            if ending != "eof":
                yield b"data: [DONE]\n\n"

        def close(self):
            closed.append(True)

    def gateway(request):
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Frames())

    with OpenAI(api_key="fixture", base_url="https://service.example/v1", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(gateway))) as client:
        transport = OpenAIPlanningTransport(client)
        if ending == "stop":
            assert transport.stream(policy, "JSON", "materials", received.append) == ModelReply(part + rest, 18, 7, 25)
        else:
            with pytest.raises(httpx.ReadError if ending == "disconnect" else ChatStreamInterrupted):
                transport.stream(policy, "JSON", "materials", received.append)
        assert policy.usage.known() == {"input_tokens": 18, "output_tokens": 7, "total_tokens": 25}
    assert requests == [("/v1/chat/completions", {
        "model": "vendor/model", "stream": True, "stream_options": {"include_usage": True},
        "response_format": {"type": "json_object"}, "max_tokens": 550,
        "messages": [{"role": "system", "content": "JSON"}, {"role": "user", "content": "materials"}],
    })]
    assert closed == [True]
