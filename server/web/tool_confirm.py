"""User-confirmed Tool execution (write / enqueue). Never called from the Ask Loop."""
from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StrictBool

from .http import Actor, Db, IdempotencyKey, WebError, idempotent
from .models import Conversation, Problem, ProblemRevision
from .schemas import PositiveVersion
from .tools import TOOLS, ToolContext, execute, suggestion_from_purpose
from .workspace import owned

router = APIRouter(tags=["tools"])


class ToolConfirmRequest(BaseModel):
    name: Literal[
        "patch_materials", "enqueue_plan", "enqueue_generation_stage",
    ]
    args: dict[str, Any] = Field(default_factory=dict)
    input_revision: PositiveVersion
    config_revision: PositiveVersion | None = None
    source_ask_seq: int | None = Field(default=None, ge=1)
    run_id: UUID | None = None
    plan_revision: PositiveVersion | None = None
    confirmed: StrictBool = True


class ToolConfirmResponse(BaseModel):
    name: str
    ok: bool
    data: Any = None
    error: dict[str, str] | None = None
    suggestion: dict | None = None


@router.post("/conversations/{conversation_id}/tools/confirm", response_model=ToolConfirmResponse)
def confirm_tool(conversation_id: UUID, body: ToolConfirmRequest, actor: Actor, db: Db,
                 request: Request, key: IdempotencyKey):
    """Execute a soft/hard tool after the user confirms the suggestion card."""
    if not body.confirmed:
        raise WebError(422, "CONFIRM_REQUIRED", "请先确认后再执行该工具。")
    spec = TOOLS.get(body.name)
    if spec is None or spec.side_effect == "read":
        raise WebError(422, "INVALID_TOOL", "该工具不能通过确认接口执行。")

    def write():
        conversation = owned(db, Conversation, conversation_id, actor.id, lock=True)
        problem = owned(db, Problem, conversation.problem_id, actor.id, shared=True)
        if problem.current_revision != body.input_revision:
            raise WebError(409, "VERSION_CONFLICT", "版本已变化，请刷新后重试。")
        revision = db.get(ProblemRevision, (problem.id, body.input_revision))
        if revision is None:
            raise WebError(404, "NOT_FOUND", "资料版本不存在。")
        ctx = ToolContext(
            db=db,
            owner_id=actor.id,
            conversation_id=conversation_id,
            revision=revision,
            question="",
            confirmed=True,
            config_revision=body.config_revision,
            source_ask_seq=body.source_ask_seq,
            run_id=body.run_id,
            plan_revision=body.plan_revision,
        )
        result = execute(
            body.name, body.args, ctx,
            allow_side_effects=frozenset({"write", "enqueue"}),
        )
        if not result.ok:
            raise WebError(
                409 if result.error_code in {"VERSION_CONFLICT", "ACTIVE_RUN_EXISTS", "MATERIALS_INCOMPLETE",
                                             "CONFIRM_REQUIRED"} else 422,
                result.error_code or "TOOL_ERROR",
                result.error_message or "工具执行失败。",
            )
        return ToolConfirmResponse(name=body.name, ok=True, data=result.data)

    return idempotent(db, actor, f"tool_confirm:{body.name}", key, request, body, write)


@router.post("/tools/suggest-from-purpose", response_model=dict)
def suggest_from_purpose(body: dict[str, Any], actor: Actor):
    """Dev/helper: map a ChoicesBlock purpose to a Tool suggestion (no side effects)."""
    del actor
    purpose = body.get("purpose")
    options = body.get("options") or []
    if not isinstance(purpose, str) or not isinstance(options, list):
        raise WebError(422, "INVALID_INPUT", "需要 purpose 与 options。")
    suggestion = suggestion_from_purpose(purpose, options)
    if suggestion is None:
        raise WebError(404, "NO_SUGGESTION", "该 purpose 没有对应的待确认工具。")
    return suggestion
