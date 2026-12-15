"""Separate the streamable answer from an optional, bounded choices record."""
from pydantic import ValidationError

from .ask_prompt import CHOICES_MARKER
from .ask_transport import AskInterrupted
from .schemas import ChoicesBlock

MAX_ASK_TEXT_BYTES = 64 * 1024
MAX_CHOICES_BYTES = 80 * 1024


class AskChoiceStream:
    def __init__(self):
        self._pending = ""
        self._text_bytes = 0
        self._in_footer = False
        self._metadata: bytearray | None = bytearray()

    def _visible(self, text: str) -> str:
        if len(text) > MAX_ASK_TEXT_BYTES - self._text_bytes:
            raise AskInterrupted("ASK_OUTPUT_LIMIT")
        self._text_bytes += len(text.encode("utf-8"))
        if self._text_bytes > MAX_ASK_TEXT_BYTES:
            raise AskInterrupted("ASK_OUTPUT_LIMIT")
        if "\x00" in text:
            raise AskInterrupted
        return text

    def _append_metadata(self, text: str, start: int = 0) -> None:
        if self._metadata is None:
            return
        remaining = MAX_CHOICES_BYTES - len(self._metadata)
        if len(text) - start <= remaining:
            try:
                data = text[start:].encode("utf-8")
            except UnicodeEncodeError:
                data = None
            if data is not None and len(data) <= remaining:
                self._metadata.extend(data)
                return
        # Drain the transport through its terminal event, without buffering an invalid tail.
        self._metadata = None

    def feed(self, chunk: str) -> str:
        if self._in_footer:
            self._append_metadata(chunk)
            return ""
        text = self._pending + chunk
        marker_at = text.find(CHOICES_MARKER)
        if marker_at >= 0:
            self._in_footer = True
            self._pending = ""
            self._append_metadata(text, marker_at + len(CHOICES_MARKER))
            return self._visible(text[:marker_at])
        # Hold only a suffix that the next network chunk could complete into the marker.
        start = text.rfind(CHOICES_MARKER[0], max(0, len(text) - len(CHOICES_MARKER) + 1))
        if start >= 0 and CHOICES_MARKER.startswith(text[start:]):
            self._pending = text[start:]
            return self._visible(text[:start])
        self._pending = ""
        return self._visible(text)

    def finish(self) -> tuple[str, ChoicesBlock | None]:
        if not self._in_footer:
            return self._visible(self._pending), None
        if not self._metadata:
            return "", None
        try:
            choices = ChoicesBlock.model_validate_json(self._metadata)
        except ValidationError:
            return "", None
        return "", choices
