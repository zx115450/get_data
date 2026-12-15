"""Agent 链路 JSONL 追踪：每次 tool call / nudge 记一行，与 job_store 进度并存。

用法：
    set_trace_context(job_id=job.id, path=job_dir / "agent_trace.jsonl")
    log_event(step=1, tool="write_gen", result="OK", args_size=4523)
    clear_trace_context()
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_binding: ContextVar[tuple[str, Path | None]] = ContextVar("agent_trace_binding", default=("", None))
_write_lock = threading.Lock()


def _prepare_path(path: str | Path) -> Path:
    target = Path(path).absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


@contextmanager
def trace_context(*, path: str | Path, job_id: str = ""):
    """Bind a trace sink for a single invocation, restoring any enclosing job."""
    token = _binding.set((job_id, _prepare_path(path)))
    try:
        yield
    finally:
        _binding.reset(token)


def set_trace_context(*, job_id: str = "", path: str | Path | None = None) -> None:
    """绑定当前执行上下文的 JSONL 输出路径，path=None 时只更新 job_id。"""
    old_job, old_path = _binding.get()
    _binding.set((job_id or old_job, _prepare_path(path) if path is not None else old_path))


def clear_trace_context() -> None:
    _binding.set(("", None))


def get_trace_path() -> Path | None:
    return _binding.get()[1]


def append_jsonl(path: Path, row: dict) -> bool:
    line = json.dumps(row, ensure_ascii=False) + "\n"
    try:
        with _write_lock, path.open("a", encoding="utf-8") as stream:
            stream.write(line)
        return True
    except OSError:
        return False


def args_size(args: dict | None) -> int:
    """估算工具参数体积（优先 content/code 字符数）。"""
    if not isinstance(args, dict):
        return 0
    content = args.get("content") or args.get("code") or args.get("source") or ""
    if isinstance(content, str) and content:
        return len(content)
    try:
        return len(json.dumps(args, ensure_ascii=False))
    except (TypeError, ValueError):
        return 0


def tool_input_digest(name: str, args: dict) -> tuple[str, int]:
    """SHA-256 of canonical JSON [tool name, effective arguments], in ASCII."""
    payload = json.dumps([name, args], sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(payload).hexdigest(), len(payload)


def audit_tool(phase, tool, step, *, arguments=None, result=None, status=None, automatic=False):
    """Record dispatch boundaries independently of aggregate tool counts and private error files."""
    path = get_trace_path()
    if path is None:
        return
    from .call_chain import current_ids

    row = {"version": 1, "time_ns": time.time_ns(), "phase": phase, "tool": tool, "step": step,
           "auto": automatic, **current_ids()}
    if arguments is not None:
        row["input_sha256"], row["input_bytes"] = tool_input_digest(tool, arguments)
    if result is not None:
        payload = result.encode("utf-8", errors="surrogatepass")
        row["output_sha256"] = hashlib.sha256(payload).hexdigest()
        row["output_bytes"] = len(payload)
        if tool == "search_authoring_guides" and phase == "finished" and status == "ok":
            from knowledge.guide_search import verified_references

            row["knowledge_refs"] = verified_references(result)
    if status is not None:
        row["status"] = status
    append_jsonl(path.with_name("tool_audit.jsonl"), row)


def log_event(
    *,
    step: int,
    tool: str,
    result: str = "",
    args_size: int = 0,
    extra: dict | None = None,
    outcome: str | None = None,
) -> None:
    """追加一行 JSONL；无绑定路径时静默跳过。"""
    job_id, path = _binding.get()
    if path is None:
        return

    if outcome is None:
        result_brief = (result or "").replace("\n", " ").strip()
        if result_brief.startswith("OK"):
            result_brief = "OK"
        elif len(result_brief) > 80:
            result_brief = result_brief[:77] + "..."
    else:
        result_brief = "OK" if outcome == "ok" else "ERROR"

    error_file = ""
    try:
        from agent.errors import is_error_text, persist_error

        if outcome in (None, "error") and is_error_text(result or ""):
            # agent_trace.jsonl 旁的 job 目录
            work = path.parent if path is not None else None
            if work is not None:
                error_file = persist_error(
                    work, result or "", tool=str(tool or ""), step=int(step or 0)
                )
    except Exception:
        error_file = ""

    tokens: dict[str, int] = {}
    try:
        from agent.llm import get_token_usage

        tokens = get_token_usage()
    except Exception:
        pass

    row: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        "job": job_id,
        "step": int(step),
        "tool": tool,
        "args_size": int(args_size or 0),
        "result": result_brief,
        "tokens_prompt": int(tokens.get("prompt_tokens") or 0),
        "tokens_completion": int(tokens.get("completion_tokens") or 0),
        "tokens_total": int(tokens.get("total_tokens") or 0),
    }
    if error_file:
        row["error_file"] = error_file
    if outcome is not None:
        row["outcome"] = outcome
        row["result_chars"] = len(result)
    if extra:
        for k, v in extra.items():
            if v is not None and k not in row:
                row[k] = v

    # Parallel tools can supply their own IDs when their events are replayed in order.
    from .call_chain import current_ids

    for key, value in current_ids().items():
        row.setdefault(key, value)
    append_jsonl(path, row)


# 兼容别名
set_agent_trace = lambda path, job_id="": set_trace_context(  # noqa: E731
    job_id=job_id, path=path
)
clear_agent_trace = clear_trace_context
log_agent_event = log_event
