"""Controlled Ask Agent Loop: multi-step read tools before the model call.

Native FC mid-stream is not required: choices 降级 remains the write/enqueue channel.
`full` never auto-executes write/enqueue (ADR-04); it only expands the read plan like
`read_only` today, leaving room for future soft auto-write product flags.
"""
from __future__ import annotations

from typing import Literal

from .handlers import ToolContext
from .runtime import execute

AskToolLoop = Literal["off", "read_only", "full"]

MAX_READ_STEPS = 4
MAX_LOOP_STEPS = 6


def planned_read_tools(intent_name: str, *, mode: AskToolLoop) -> list[str]:
    """Deterministic tool plan for one Ask turn (digest-stable)."""
    tools = ["get_stage_status"]
    if mode == "off":
        if intent_name in {"list_packs", "download_pack"}:
            tools.append("list_conversation_packs")
        if intent_name == "export_markdown":
            tools.append("export_statement_markdown")
        return tools[:MAX_READ_STEPS]

    # read_only / full: richer read orchestration within the same turn.
    if intent_name in {"list_packs", "download_pack"}:
        tools.append("list_conversation_packs")
    if intent_name == "explain_error":
        tools.append("explain_generation_failure")
    if intent_name == "export_markdown":
        tools.append("export_statement_markdown")
    # status already covered by get_stage_status; optionally attach packs when asking
    # about both progress and history in one breath (status + pack keywords → list_packs intent).
    if intent_name == "status" and mode == "full":
        # full may prefetch packs so the model can compare progress vs pack history.
        tools.append("list_conversation_packs")
    return tools[:MAX_READ_STEPS]


def run_read_loop(
    ctx: ToolContext,
    intent_name: str,
    *,
    mode: AskToolLoop = "off",
) -> tuple[dict | None, list[dict] | None, dict | None, dict | None, list[dict]]:
    """Execute the planned read tools. Returns (stage, packs, failure, export, tool_results)."""
    plan = planned_read_tools(intent_name, mode=mode)
    results: list[dict] = []
    stage: dict | None = None
    packs: list[dict] | None = None
    failure: dict | None = None
    export: dict | None = None
    steps = 0
    for name in plan:
        if steps >= MAX_LOOP_STEPS:
            break
        result = execute(name, {}, ctx)
        results.append(result.as_public())
        steps += 1
        if not result.ok:
            continue
        if name == "get_stage_status" and isinstance(result.data, dict):
            stage = result.data
        elif name == "list_conversation_packs" and isinstance(result.data, list):
            packs = result.data
        elif name == "explain_generation_failure" and isinstance(result.data, dict):
            failure = result.data
        elif name == "export_statement_markdown" and isinstance(result.data, dict):
            export = result.data
    return stage, packs, failure, export, results
