"""Stable W3C identifiers shared by the local kit runner and Web workers."""
import hashlib
from uuid import UUID


def span_id(task: UUID, key: str) -> str:
    value = hashlib.sha256(f"get-data:web:{task.hex}:{key}".encode("ascii")).hexdigest()[:16]
    return value if value != "0" * 16 else "0000000000000001"


def run_traceparent(run_id: UUID) -> str:
    return f"00-{run_id.hex}-{span_id(run_id, 'root')}-01"


def model_traceparent(task: UUID) -> str:
    return f"00-{task.hex}-{span_id(task, 'call')}-01"
