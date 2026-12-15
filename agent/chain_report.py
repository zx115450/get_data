"""Read completed spans from a local job's call_chain.jsonl."""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import re

from agent.tools.schema import FUNCTIONS


_TRACE_ID = re.compile(r"[0-9a-f]{32}")
_SPAN_ID = re.compile(r"[0-9a-f]{16}")
_OPERATION_NAME = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
_INT_FIELDS = {
    "cli.gen_kit": {"input_revision": 1, "plan_revision": 1},
    "agent.tool": {"step": 1},
    "agent.tool_rejected": {"step": 1},
    "agent.model": {"step": 1, "tool_calls": 0},
    "batch.case": {"index": 1},
    "batch.generate": {"count": 0, "ok": 0, "bad": 0, "reused": 0},
    "llm.request": {"attempt": 1},
    "job.repair": {"attempt": 1},
    "job.batch_repair": {"attempt": 1},
}
_BOOL_FIELDS = {"agent.tool": ("auto",), "job.run": ("reused_package", "special_failed")}
_ENUM_FIELDS = {
    "batch.case": {"phase": ("generator", "validator", "standard", "archive")},
    "job.verify": {"tier": ("fast", "full")},
    "job.repair": {"action": ("fix", "rewrite")},
    "job.pack": {"artifact": ("data", "sources", "checker")},
}


def _is_id(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _attributes(name: str, source: dict) -> dict:
    result = {}
    for key, minimum in _INT_FIELDS.get(name, {}).items():
        value = source.get(key)
        if type(value) is int and value >= minimum:
            result[key] = value
    if name in ("agent.tool", "agent.tool_rejected"):
        tool = source.get("tool")
        result["tool"] = tool if isinstance(tool, str) and tool in FUNCTIONS else "unknown"
    if name == "llm.request":
        op = source.get("operation")
        result["operation"] = op if op in ("chat", "chat_text", "embed", "other") else "other"
    for key in _BOOL_FIELDS.get(name, ()):
        if type(source.get(key)) is bool:
            result[key] = source[key]
    for key, choices in _ENUM_FIELDS.get(name, {}).items():
        if source.get(key) in choices:
            result[key] = source[key]
    return result


def _parse_span(row, line: int) -> tuple[str, dict]:
    try:
        trace, span, parent = row["trace_id"], row["span_id"], row["parent_span_id"]
        name, status, attrs = row["name"], row["status"], row["attributes"]
        start, end = row["start_time_ns"], row["end_time_ns"]
    except (KeyError, TypeError):
        raise ValueError(f"第 {line} 行缺少链路字段") from None
    if not (_is_id(trace, _TRACE_ID) and _is_id(span, _SPAN_ID)
            and (parent is None or _is_id(parent, _SPAN_ID))
            and isinstance(name, str) and name and status in ("OK", "ERROR", "UNSET")
            and type(start) is int and type(end) is int and 0 <= start <= end < 2**64
            and isinstance(attrs, dict)):
        raise ValueError(f"第 {line} 行的链路字段无效")
    display_name = name if _OPERATION_NAME.fullmatch(name) else "unknown"
    return trace, {"span_id": span, "parent_span_id": parent, "name": display_name, "status": status,
                   "start_time_ns": start, "end_time_ns": end, "duration_ns": end - start,
                   "attributes": _attributes(name, attrs)}


def _order_spans(records: dict) -> list[dict]:
    # Parents may finish after children, or still be running and absent from the file.
    children = defaultdict(list)
    for span in sorted(records.values(), key=lambda s: (s["start_time_ns"], s["span_id"])):
        parent = span["parent_span_id"]
        span["parent_missing"] = parent is not None and parent not in records
        children[None if span["parent_missing"] else parent].append(span)
    ordered = []
    stack = [(span, 0) for span in reversed(children[None])]
    while stack:
        span, depth = stack.pop()
        span["depth"] = depth
        ordered.append(span)
        stack.extend((child, depth + 1) for child in reversed(children[span["span_id"]]))
    if len(ordered) != len(records):
        raise ValueError("链路记录出现循环父子关系")
    return ordered


def read_chain(path: Path, *, errors_only: bool = False) -> dict:
    if path.is_dir():
        path = path / "call_chain.jsonl"
    by_trace = defaultdict(dict)
    partial = False
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                if not raw.endswith(b"\n"):
                    partial = True
                    break
                raise ValueError(f"第 {line} 行不是有效的 JSON 对象") from None
            trace, span = _parse_span(row, line)
            if span["span_id"] in by_trace[trace]:
                raise ValueError(f"第 {line} 行在同一 trace 中重复使用 span_id")
            by_trace[trace][span["span_id"]] = span
    traces = [{"trace_id": tid, "spans": _order_spans(records)} for tid, records in by_trace.items()]
    traces.sort(key=lambda t: (min(s["start_time_ns"] for s in t["spans"]), t["trace_id"]))
    report = {"traces": traces, "incomplete_tail": partial}
    if errors_only:
        error_count = 0
        for trace in traces:
            ordered = trace["spans"]
            keep = {s["span_id"] for s in ordered if s["status"] == "ERROR"}
            error_count += len(keep)
            # Children precede their parents in reverse tree order.
            for span in reversed(ordered):
                if span["span_id"] in keep and span["parent_span_id"] is not None:
                    keep.add(span["parent_span_id"])
            trace["spans"] = [s for s in ordered if s["span_id"] in keep]
        report["traces"] = [trace for trace in traces if trace["spans"]]
        report["error_count"] = error_count
    return report


def format_chain(report: dict) -> str:
    lines = []
    for trace in report["traces"]:
        lines.append(f"Trace {trace['trace_id']}")
        for span in trace["spans"]:
            details = "".join(f" {k}={v}" for k, v in span["attributes"].items())
            if span["parent_missing"]:
                details += f"（父记录 {span['parent_span_id']} 尚未出现）"
            lines.append(f"{'  ' * (span['depth'] + 1)}{span['name']} [{span['status']}] "
                         f"{span['duration_ns'] / 1_000_000:.3f} ms{details}")
    if not lines:
        lines.append("暂无已记录的失败调用。" if "error_count" in report else "暂无已完成的调用记录。")
    if report["incomplete_tail"]:
        lines.append("最后一行尚未写完，已显示此前的完整记录。")
    return "\n".join(lines)
