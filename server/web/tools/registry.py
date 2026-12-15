"""Web Ask Tool contracts: schema, side effects, confirm policy, and API mapping.

Phase 0 extracts the registry. Handlers and Runtime (Phase 1+) execute only what
is registered here. Write/enqueue tools are documented for later stages; they are
not auto-dispatched by the Ask read path.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Literal

SideEffect = Literal["read", "write", "enqueue"]
Confirm = Literal["none", "soft", "hard"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict
    side_effect: SideEffect
    timeout_ms: int
    retry_max: int
    retryable: tuple[str, ...]
    confirm: Confirm
    maps_to: str


def _empty_object() -> dict:
    return {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }


def _materials_patch_params() -> dict:
    return {
        "type": "object",
        "properties": {
            "fields": {
                "type": "object",
                "description": "One or more material fields to replace.",
                "properties": {
                    "statement": {"type": "string", "maxLength": 20000},
                    "input_description": {"type": "string", "maxLength": 20000},
                    "output_description": {"type": "string", "maxLength": 20000},
                },
                "additionalProperties": False,
                "minProperties": 1,
            },
        },
        "required": ["fields"],
        "additionalProperties": False,
    }


TOOLS: dict[str, ToolSpec] = {
    "list_conversation_packs": ToolSpec(
        name="list_conversation_packs",
        description="列出本会话成功的 data.zip 版本（无源码）。",
        parameters=_empty_object(),
        side_effect="read",
        timeout_ms=5000,
        retry_max=2,
        retryable=("TIMEOUT", "DB_UNAVAILABLE"),
        confirm="none",
        maps_to="generation.conversation_packs / GET …/generation packs",
    ),
    "get_stage_status": ToolSpec(
        name="get_stage_status",
        description="返回本会话当前资料版本的阶段索引（ready/missing/busy，无源码）。",
        parameters=_empty_object(),
        side_effect="read",
        timeout_ms=5000,
        retry_max=2,
        retryable=("TIMEOUT", "DB_UNAVAILABLE"),
        confirm="none",
        maps_to="stage_dossier.load_stage / stage_index（Ask payload.stage）",
    ),
    "patch_materials": ToolSpec(
        name="patch_materials",
        description="写入题面 / 输入说明 / 输出说明（需确认）。",
        parameters=_materials_patch_params(),
        side_effect="write",
        timeout_ms=8000,
        retry_max=0,
        retryable=(),
        confirm="soft",
        maps_to="purpose=statement|input_description|output_description|materials → patch revision",
    ),
    "enqueue_plan": ToolSpec(
        name="enqueue_plan",
        description="按完整造数目标创建正式规划任务（硬确认）。",
        parameters={
            "type": "object",
            "properties": {
                "goal": {"type": "string", "minLength": 1, "maxLength": 8000},
            },
            "required": ["goal"],
            "additionalProperties": False,
        },
        side_effect="enqueue",
        timeout_ms=10000,
        retry_max=0,
        retryable=(),
        confirm="hard",
        maps_to="purpose=start → Workspace.startFromDialogue / planning enqueue",
    ),
    "enqueue_generation_stage": ToolSpec(
        name="enqueue_generation_stage",
        description="从生成器 / 校验器 / 打包入口继续生成（硬确认）。",
        parameters={
            "type": "object",
            "properties": {
                "entry": {
                    "type": "string",
                    "enum": ["generator", "validator", "pack"],
                },
            },
            "required": ["entry"],
            "additionalProperties": False,
        },
        side_effect="enqueue",
        timeout_ms=10000,
        retry_max=0,
        retryable=(),
        confirm="hard",
        maps_to="purpose=resume → POST /runs/{id}/generation {entry}",
    ),
    "explain_generation_failure": ToolSpec(
        name="explain_generation_failure",
        description="读取最近失败生成任务的报告摘要，供解读原因（无密钥/完整源码）。",
        parameters=_empty_object(),
        side_effect="read",
        timeout_ms=5000,
        retry_max=1,
        retryable=("TIMEOUT", "DB_UNAVAILABLE"),
        confirm="none",
        maps_to="intent explain_error + GenerationJob.report（只读摘要）",
    ),
    "export_statement_markdown": ToolSpec(
        name="export_statement_markdown",
        description="导出本版题面为 OJ 风格 Markdown 文件（描述/输入/输出/样例/提示），返回下载路径。",
        parameters=_empty_object(),
        side_effect="read",
        timeout_ms=5000,
        retry_max=1,
        retryable=("TIMEOUT", "DB_UNAVAILABLE"),
        confirm="none",
        maps_to="GET /problems/{id}/revisions/{n}/statement.md",
    ),
}


def get_tool(name: str) -> ToolSpec | None:
    return TOOLS.get(name)


def tool_contracts() -> dict:
    """Machine-readable public contracts for docs, tests, and future FC adapters."""
    return {
        "version": 1,
        "tools": [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": deepcopy(spec.parameters),
                "side_effect": spec.side_effect,
                "timeout_ms": spec.timeout_ms,
                "retry": {"max": spec.retry_max, "retryable": list(spec.retryable)},
                "confirm": spec.confirm,
                "maps_to": spec.maps_to,
            }
            for spec in TOOLS.values()
        ],
    }


# Stable name → existing façade / HTTP surface (Phase 0 mapping table).
API_MAPPING: dict[str, str] = {name: spec.maps_to for name, spec in TOOLS.items()}
