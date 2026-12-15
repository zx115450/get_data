"""The common streaming Chat Completions interface used by personal providers."""
from collections.abc import Iterator

from .model_usage import TokenUsage

THINK_MARK = "\x1eT"
ANSWER_MARK = "\x1eA"
_OPEN = "<think>"
_CLOSE = "</think>"


class ChatStreamInterrupted(RuntimeError):
    def __init__(self, reason: str | None):
        super().__init__("chat completion did not finish normally")
        self.reason = reason


def answer_text(piece: str) -> str:
    """Drop thinking pieces. Answer pieces may carry the stream marker."""
    if piece.startswith(THINK_MARK):
        return ""
    if piece.startswith(ANSWER_MARK):
        return piece[len(ANSWER_MARK):]
    return piece


def think_text(piece: str) -> str:
    """Keep only thinking pieces from the marked stream."""
    if piece.startswith(THINK_MARK):
        return piece[len(THINK_MARK):]
    return ""


class _ThinkTags:
    """Pull <think> regions out of a content stream without eating the answer."""

    def __init__(self):
        self._buf = ""
        self._inside = False

    def feed(self, text: str) -> list[tuple[str, str]]:
        self._buf += text
        pieces: list[tuple[str, str]] = []
        while self._buf:
            token = _CLOSE if self._inside else _OPEN
            at = self._buf.find(token)
            if at < 0:
                hold = _tag_suffix(self._buf, token)
                emit = self._buf[:-len(hold)] if hold else self._buf
                if emit:
                    pieces.append(("think" if self._inside else "text", emit))
                self._buf = hold
                break
            if at:
                pieces.append(("think" if self._inside else "text", self._buf[:at]))
            self._buf = self._buf[at + len(token):]
            self._inside = not self._inside
        return pieces

    def finish(self) -> list[tuple[str, str]]:
        if not self._buf:
            return []
        kind = "think" if self._inside else "text"
        text = self._buf
        self._buf = ""
        return [(kind, text)]


def _tag_suffix(text: str, token: str) -> str:
    for size in range(min(len(token) - 1, len(text)), 0, -1):
        if token.startswith(text[-size:]):
            return text[-size:]
    return ""


def _emit(kind: str, text: str) -> str:
    if not text:
        return ""
    return (THINK_MARK if kind == "think" else ANSWER_MARK) + text


def chat_text(client, model: str, max_tokens: int, system: str, user: str, usage: TokenUsage,
              *, json_object: bool = False, json_schema: bool = False) -> Iterator[str]:
    finished = None
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    tags = _ThinkTags()

    def open_stream(*, format_mode: str, include_usage: bool):
        options = {}
        if format_mode == "json_schema":
            from .workflow.plan_schema import CHAT_RESPONSE_FORMAT
            options["response_format"] = CHAT_RESPONSE_FORMAT
        elif format_mode == "json_object":
            options["response_format"] = {"type": "json_object"}
        if include_usage:
            options["stream_options"] = {"include_usage": True}
        return client.chat.completions.create(
            model=model, max_tokens=max_tokens, stream=True, messages=messages, **options)

    # Prefer schema → json_object → plain text; degrade when a vendor rejects an option.
    if json_schema:
        format_modes = ("json_schema", "json_object", "plain")
    elif json_object:
        format_modes = ("json_object", "plain")
    else:
        format_modes = ("plain",)
    attempts = [
        {"format_mode": mode, "include_usage": usage_flag}
        for mode in format_modes
        for usage_flag in (True, False)
    ]
    stream_cm = None
    last_error = None
    for attempt in attempts:
        try:
            stream_cm = open_stream(**attempt)
            break
        except Exception as error:
            last_error = error
    if stream_cm is None:
        raise last_error  # type: ignore[misc]
    with stream_cm as stream:
        for chunk in stream:
            usage.observe(chunk.usage, chat=True)
            for choice in chunk.choices or ():
                if choice.index != 0:
                    continue
                if finished is not None:
                    raise ChatStreamInterrupted("invalid")
                if choice.finish_reason is not None:
                    finished = choice.finish_reason
                delta = choice.delta
                if not delta:
                    continue
                reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                if reasoning:
                    yield _emit("think", reasoning)
                content = delta.content or delta.refusal
                if content:
                    for kind, text in tags.feed(content):
                        emitted = _emit(kind, text)
                        if emitted:
                            yield emitted
    for kind, text in tags.finish():
        emitted = _emit(kind, text)
        if emitted:
            yield emitted
    # A usage-only chunk can follow the finish reason. Always drain through it.
    if finished != "stop":
        raise ChatStreamInterrupted(finished)
