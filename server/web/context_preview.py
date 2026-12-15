"""Preview the actual, budgeted Ask input locally, without creating a turn."""
import json
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, StrictBool

from . import ask_context, ask_prompt
from .http import Actor, Db, WebError, version_conflict
from .models import Conversation, Problem, ProblemRevision
from .schemas import NewMessage, PositiveVersion
from .workspace import owned

router = APIRouter(tags=["ask"])


class PreviewRequest(NewMessage):
    input_revision: PositiveVersion
    workspace_context_version: PositiveVersion | None = None
    include_history: StrictBool = True


class MaterialText(BaseModel):
    statement: str
    input_description: str
    output_description: str


class PreviousTurn(BaseModel):
    question: str
    answer: str


class ContextPreview(BaseModel):
    input_revision: int
    materials: MaterialText
    workspace_context_version: int | None
    workspace_context: str | None
    history: list[PreviousTurn]
    question: str
    used_bytes: int
    budget_bytes: int
    preview_digest: str


@router.post("/conversations/{conversation_id}/ask/context-preview", response_model=ContextPreview)
def preview_context(conversation_id: UUID, body: PreviewRequest, actor: Actor, db: Db, request: Request):
    conversation = owned(db, Conversation, conversation_id, actor.id, shared=True)
    problem = owned(db, Problem, conversation.problem_id, actor.id, shared=True)
    if problem.current_revision != body.input_revision:
        raise version_conflict()
    revision = db.get(ProblemRevision, (problem.id, body.input_revision))
    note = ask_context.resolve_workspace_context(db, actor.id, conversation.id, revision.number, body.workspace_context_version)
    try:
        instructions, payload = ask_context.ask_input(
            db, conversation.id, revision, None, body.text,
            owner_id=actor.id, workspace_context=note, include_history=body.include_history,
            tool_loop=getattr(request.app.state.settings, "ask_tool_loop", "off"),
        )
    except ValueError:
        raise WebError(422, "ASK_INPUT_INVALID", "本轮所选资料和问题超出 Ask 输入范围，请缩短后重试。") from None
    source = json.loads(payload)
    history = source["history"]
    return ContextPreview(input_revision=revision.number, materials=MaterialText(**source["materials"]),
                          workspace_context_version=body.workspace_context_version,
                          workspace_context=source.get("workspace_context"),
                          history=[PreviousTurn(question=q["content"], answer=a["content"])
                                   for q, a in zip(history[::2], history[1::2])],
                          question=source["question"], used_bytes=len(instructions.encode()) + len(payload.encode()),
                          budget_bytes=ask_prompt.MAX_ASK_PROMPT_BYTES,
                          preview_digest=ask_prompt.ask_input_digest(instructions, payload))
