"""Plain-text streaming transport for explicitly authorized Ask conversations."""
from collections.abc import Iterator
from dataclasses import dataclass, field
from uuid import UUID

from .chat_stream import ChatStreamInterrupted, THINK_MARK, answer_text, chat_text
from .model_usage import TokenUsage


@dataclass(frozen=True)
class AskRequest:
    model: str
    max_output_tokens: int
    instructions: str
    user_input: str
    config_revision: int | None = None
    owner_id: UUID | None = None
    personal: bool = False
    usage: TokenUsage = field(default_factory=TokenUsage, compare=False, repr=False)


class AskInterrupted(Exception):
    def __init__(self, code: str = "ASK_INTERRUPTED"):
        self.code = code
        super().__init__(code)


class OpenAIAskTransport:
    def __init__(self, client):
        self.client = client

    def __call__(self, work: AskRequest) -> Iterator[str]:
        if work.personal:
            try:
                yield from chat_text(self.client, work.model, work.max_output_tokens, work.instructions,
                                     work.user_input, work.usage, json_object=False)
            except ChatStreamInterrupted as error:
                code = {"length": "ASK_INCOMPLETE", None: "ASK_INTERRUPTED"}.get(error.reason, "ASK_PROVIDER_FAILED")
                raise AskInterrupted(code) from None
            return
        with self.client.responses.create(
            model=work.model, instructions=work.instructions, input=work.user_input,
            max_output_tokens=work.max_output_tokens, tools=[], store=False, stream=True,
        ) as stream:
            for event in stream:
                work.usage.observe(getattr(getattr(event, "response", None), "usage", None))
                if event.type in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                    if event.delta:
                        yield THINK_MARK + event.delta
                elif event.type in ("response.output_text.delta", "response.refusal.delta"):
                    if event.delta:
                        yield event.delta
                elif event.type == "response.completed" and event.response.status == "completed":
                    return
                elif event.type == "response.incomplete":
                    raise AskInterrupted("ASK_INCOMPLETE")
                elif event.type in ("response.failed", "error"):
                    raise AskInterrupted("ASK_PROVIDER_FAILED")
        # EOF without the completion event can leave a syntactically plausible partial answer.
        raise AskInterrupted
