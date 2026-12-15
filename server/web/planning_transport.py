"""Network transport for the opt-in planning worker, not loaded by the HTTP API."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing

from openai import OpenAI

from .chat_stream import answer_text, chat_text
from .workflow.plan_schema import MODEL_DRAFT_FORMAT
from .workflow.planning import MAX_RESPONSE_BYTES, ModelReply, Policy


class OpenAIPlanningTransport:
    def __init__(self, client: OpenAI):
        self.client = client

    def _options(self, policy, system, user, *, use_schema: bool = True):
        fmt = MODEL_DRAFT_FORMAT if use_schema else {"type": "json_object"}
        return dict(model=policy.model, instructions=system, input=user, max_output_tokens=policy.max_output_tokens,
                    text={"format": fmt}, tools=[], store=False)

    def __call__(self, policy: Policy, system: str, user: str) -> ModelReply:
        if policy.personal:
            return self.stream(policy, system, user, lambda _: None)
        try:
            response = self.client.responses.create(**self._options(policy, system, user, use_schema=True))
        except Exception:
            # Older models / proxies may reject json_schema; fall back to JSON mode.
            response = self.client.responses.create(**self._options(policy, system, user, use_schema=False))
        policy.usage.observe(response.usage)
        return ModelReply(response.output_text if response.status == "completed" else "", **policy.usage.known())

    def stream(self, policy: Policy, system: str, user: str, on_prefix: Callable[[str], None]) -> ModelReply:
        text = ""
        size = 0

        def append(delta: str) -> None:
            nonlocal size, text
            size += len(delta.encode("utf-8"))
            if size > MAX_RESPONSE_BYTES:
                raise ValueError("planning response exceeds size limit")
            text += delta
            on_prefix(text)

        if policy.personal:
            with closing(chat_text(self.client, policy.model, policy.max_output_tokens, system, user, policy.usage,
                                   json_schema=True)) as parts:
                for delta in parts:
                    if body := answer_text(delta):
                        append(body)
            return ModelReply(text, **policy.usage.known())

        try:
            stream = self.client.responses.create(**self._options(policy, system, user, use_schema=True), stream=True)
        except Exception:
            stream = self.client.responses.create(**self._options(policy, system, user, use_schema=False), stream=True)
        with stream as response:
            for event in response:
                policy.usage.observe(getattr(getattr(event, "response", None), "usage", None))
                if event.type == "response.output_text.delta":
                    append(event.delta)
                elif event.type in ("response.completed", "response.incomplete", "response.failed"):
                    final = event.response
                    return ModelReply(final.output_text if final.status == "completed" else "", **policy.usage.known())
                elif event.type == "error":
                    break
        raise RuntimeError("planning stream ended without a terminal response")
