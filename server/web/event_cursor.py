"""SSE cursor protocol, independent of HTTP and the database."""
from uuid import UUID

MAX_SEQUENCE = 9_223_372_036_854_775_807


def parse_cursor(run_id: UUID, header: str | None, after: int) -> int:
    if header is None:
        return after
    prefix, sep, value = header.partition(":")
    if (not sep or prefix != str(run_id) or not 1 <= len(value) <= 19
            or not value.isascii() or not value.isdecimal() or int(value) > MAX_SEQUENCE):
        raise ValueError("invalid cursor for this run")
    return int(value)


def needs_snapshot(after: int, end: int, sequences: list[int]) -> bool:
    if after > end:
        return True
    if not sequences:
        return after < end
    return sequences != list(range(after + 1, after + 1 + len(sequences))) or sequences[-1] > end
