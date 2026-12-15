"""Thin Tool Runtime: schema validate → auth scope → soft timeout → retry → ToolResult.

DB-bound tools run on the caller's Session (not a worker thread) so SQLAlchemy stays
single-threaded; timeout is enforced as a post-execution soft limit plus retry policy.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.exc import DBAPIError, OperationalError

from .errors import ToolError
from .handlers import HANDLERS, ToolContext
from .registry import ToolSpec, get_tool

log = logging.getLogger(__name__)
_JSON_TYPES = {"string": str, "integer": int, "boolean": bool, "number": (int, float)}


@dataclass(frozen=True)
class ToolResult:
    name: str
    ok: bool
    data: Any = None
    error_code: str | None = None
    error_message: str | None = None
    duration_ms: int = 0
    attempts: int = 1

    def as_public(self) -> dict:
        """Deterministic slice for Ask payload / audit (no secrets)."""
        row: dict[str, Any] = {
            "name": self.name,
            "ok": self.ok,
            "duration_ms": self.duration_ms,
            "attempts": self.attempts,
        }
        if self.ok:
            row["data"] = self.data
        else:
            row["error"] = {"code": self.error_code or "TOOL_ERROR", "message": self.error_message or ""}
        return row


def validate_args(spec: ToolSpec, args: dict | None) -> dict:
    """Single validation gate. Handlers may assume args are legal afterward."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ToolError("INVALID_ARGS", "工具参数必须是 JSON 对象。")
    schema = spec.parameters
    properties = schema.get("properties") or {}
    if schema.get("additionalProperties") is False and args.keys() - properties.keys():
        raise ToolError("INVALID_ARGS", f"{spec.name} 含未声明的参数。")
    required = schema.get("required") or []
    for key in required:
        if key not in args:
            raise ToolError("INVALID_ARGS", f"{spec.name} 缺少必填参数 {key}。")
    for key, value in args.items():
        prop = properties.get(key)
        if prop is None:
            continue
        _check_value(spec.name, key, value, prop)
    return args


def _check_value(tool: str, key: str, value: Any, prop: dict) -> None:
    kind = prop.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            raise ToolError("INVALID_ARGS", f"{tool} 参数 {key} 必须是 object。")
        nested = prop.get("properties") or {}
        if prop.get("additionalProperties") is False and value.keys() - nested.keys():
            raise ToolError("INVALID_ARGS", f"{tool} 参数 {key} 含未声明的字段。")
        min_props = prop.get("minProperties")
        if min_props is not None and len(value) < min_props:
            raise ToolError("INVALID_ARGS", f"{tool} 参数 {key} 至少需要 {min_props} 个字段。")
        required = prop.get("required") or []
        for nested_key in required:
            if nested_key not in value:
                raise ToolError("INVALID_ARGS", f"{tool} 参数 {key}.{nested_key} 必填。")
        for nested_key, nested_value in value.items():
            nested_prop = nested.get(nested_key)
            if nested_prop is not None:
                _check_value(tool, f"{key}.{nested_key}", nested_value, nested_prop)
        return
    if kind == "array":
        if not isinstance(value, list):
            raise ToolError("INVALID_ARGS", f"{tool} 参数 {key} 必须是 array。")
        return
    expected = _JSON_TYPES.get(kind) if isinstance(kind, str) else None
    if expected is not None and not isinstance(value, expected):
        raise ToolError("INVALID_ARGS", f"{tool} 参数 {key} 必须是 {kind}。")
    if isinstance(value, str):
        if "minLength" in prop and len(value) < prop["minLength"]:
            raise ToolError("INVALID_ARGS", f"{tool} 参数 {key} 过短。")
        if "maxLength" in prop and len(value) > prop["maxLength"]:
            raise ToolError("INVALID_ARGS", f"{tool} 参数 {key} 过长。")
    if "enum" in prop and value not in prop["enum"]:
        raise ToolError("INVALID_ARGS", f"{tool} 参数 {key} 不在允许枚举内。")


def _authorize(ctx: ToolContext) -> None:
    if ctx.db is None or ctx.owner_id is None or ctx.conversation_id is None or ctx.revision is None:
        raise ToolError("UNAUTHORIZED", "缺少会话或资料版本上下文，无法执行工具。")


def execute(
    name: str,
    args: dict | None,
    ctx: ToolContext,
    *,
    allow_side_effects: frozenset[Literal["read", "write", "enqueue"]] | None = None,
) -> ToolResult:
    """Run one registered tool. Default allow list is read-only."""
    allowed = allow_side_effects if allow_side_effects is not None else frozenset({"read"})
    spec = get_tool(name)
    if spec is None:
        return ToolResult(name=name, ok=False, error_code="UNKNOWN_TOOL", error_message=f"未知工具 {name}")
    if spec.side_effect not in allowed:
        return ToolResult(
            name=name, ok=False, error_code="SIDE_EFFECT_DENIED",
            error_message=f"{name} 的 side_effect={spec.side_effect} 不在本路径允许范围。",
        )
    if spec.confirm != "none" and not getattr(ctx, "confirmed", False):
        return ToolResult(
            name=name, ok=False, error_code="CONFIRM_REQUIRED",
            error_message=f"{name} 需要用户确认后才能执行。",
        )
    handler = HANDLERS.get(name)
    if handler is None:
        return ToolResult(
            name=name, ok=False, error_code="NOT_IMPLEMENTED",
            error_message=f"{name} 尚未实现执行器（契约已登记）。",
        )
    try:
        clean = validate_args(spec, args)
        _authorize(ctx)
    except ToolError as err:
        return ToolResult(name=name, ok=False, error_code=err.code, error_message=err.message)

    attempts = 0
    last_error: ToolError | None = None
    started = time.perf_counter()
    max_attempts = 1 + max(0, spec.retry_max)
    while attempts < max_attempts:
        attempts += 1
        attempt_started = time.perf_counter()
        try:
            data = handler(ctx, clean)
            attempt_ms = int((time.perf_counter() - attempt_started) * 1000)
            duration_ms = int((time.perf_counter() - started) * 1000)
            # Soft budget: Session-bound handlers cannot be pre-empted; over-budget
            # attempts are rejected (and retried when TIMEOUT is retryable).
            if attempt_ms > spec.timeout_ms:
                last_error = ToolError(
                    "TIMEOUT",
                    f"{name} 超过 {spec.timeout_ms}ms 预算（实际 {attempt_ms}ms）。",
                )
                log.warning(
                    "tool soft timeout name=%s budget_ms=%s duration_ms=%s attempt=%s",
                    name, spec.timeout_ms, attempt_ms, attempts,
                )
                if "TIMEOUT" not in spec.retryable or attempts >= max_attempts:
                    break
                continue
            return ToolResult(name=name, ok=True, data=data, duration_ms=duration_ms, attempts=attempts)
        except ToolError as err:
            last_error = err
            if err.code not in spec.retryable or attempts >= max_attempts:
                break
        except (OperationalError, DBAPIError) as err:
            last_error = ToolError("DB_UNAVAILABLE", "数据库暂时不可用。")
            if "DB_UNAVAILABLE" not in spec.retryable or attempts >= max_attempts:
                break
            del err
        except Exception:
            last_error = ToolError("TOOL_ERROR", f"{name} 执行异常。")
            break
    duration_ms = int((time.perf_counter() - started) * 1000)
    assert last_error is not None
    return ToolResult(
        name=name, ok=False, error_code=last_error.code, error_message=last_error.message,
        duration_ms=duration_ms, attempts=attempts,
    )


def read_tools_for_ask(
    ctx: ToolContext, *, include_packs: bool = False, stage: dict | None = None,
    tool_results: list[dict] | None = None,
) -> tuple[dict | None, list[dict] | None, list[dict]]:
    """Backward-compatible Phase 1 helper; prefer tools.loop.run_read_loop."""
    from .loop import run_read_loop

    intent = "list_packs" if include_packs else "status"
    # Preserve caller-supplied stage/results when extending with packs only.
    if stage is not None and include_packs:
        packs_result = execute("list_conversation_packs", {}, ctx)
        results = list(tool_results) if tool_results is not None else []
        results.append(packs_result.as_public())
        packs = packs_result.data if packs_result.ok and isinstance(packs_result.data, list) else []
        return stage, packs, results
    got_stage, packs, _failure, _export, results = run_read_loop(ctx, intent, mode="off")
    if tool_results is not None and stage is None and not include_packs:
        return got_stage, packs, results
    return got_stage, packs, results
