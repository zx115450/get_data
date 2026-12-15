from __future__ import annotations

from typing import Annotated, TypeVar
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .http import Actor, Db, IdempotencyKey, WebError, idempotent, not_found, version_conflict
from .models import Conversation, Message, Problem, ProblemRevision, Run
from .schemas import (
    ChoicesBlock, ConversationInfo, Materials, MessageInfo, MessageWindow, NewConversation, NewMessage, NewProblem,
    NewRevision, ProblemInfo, RevisionDetail, RevisionInfo,
)
from .security import content_digest
from .statement_markdown import build_problem_markdown, safe_filename

router = APIRouter(tags=["workspace"])
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
Cursor = Annotated[int, Query(ge=0, le=9_223_372_036_854_775_807)]
RevisionNumber = Annotated[int, Query(ge=1, le=2_147_483_647)]
Owned = TypeVar("Owned", Problem, Conversation, Run)


def owned(db: Session, model: type[Owned], object_id: UUID, owner_id: UUID,
          *, lock: bool = False, shared: bool = False) -> Owned:
    statement = select(model).where(model.id == object_id, model.owner_id == owner_id)
    if lock or shared:
        statement = statement.with_for_update(read=shared)
    record = db.scalar(statement)
    if record is None:
        raise not_found()
    return record


def _insert_revision(db: Session, problem: Problem, materials: Materials) -> ProblemRevision:
    snapshot = materials.model_dump(mode="json")
    revision = ProblemRevision(problem_id=problem.id, number=problem.current_revision,
                               materials=snapshot, digest=content_digest(snapshot))
    db.add(revision)
    db.flush()
    return revision


@router.post("/problems", status_code=201, response_model=ProblemInfo)
def create_problem(body: NewProblem, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    def write():
        problem = Problem(owner_id=actor.id, title=body.title, current_revision=1)
        db.add(problem)
        db.flush()
        _insert_revision(db, problem, body.materials)
        return ProblemInfo.model_validate(problem)

    return idempotent(db, actor, "create_problem", key, request, body, write)


@router.get("/problems/{problem_id}", response_model=ProblemInfo)
def get_problem(problem_id: UUID, actor: Actor, db: Db):
    return owned(db, Problem, problem_id, actor.id)


@router.post("/problems/{problem_id}/revisions", status_code=201, response_model=RevisionInfo)
def revise_problem(problem_id: UUID, body: NewRevision, actor: Actor, db: Db, request: Request,
                   key: IdempotencyKey):
    def write():
        problem = owned(db, Problem, problem_id, actor.id, lock=True)
        if problem.current_revision != body.expected_version or problem.current_revision == 2_147_483_647:
            raise version_conflict()
        problem.current_revision += 1
        return RevisionInfo.model_validate(_insert_revision(db, problem, body.materials))

    return idempotent(db, actor, "revise_problem", key, request, body, write)


@router.get("/problems/{problem_id}/revisions/{number}", response_model=RevisionDetail)
def get_revision(problem_id: UUID, number: int, actor: Actor, db: Db):
    owned(db, Problem, problem_id, actor.id)
    if not 1 <= number <= 2_147_483_647:
        raise not_found()
    revision = db.get(ProblemRevision, (problem_id, number))
    if revision is None:
        raise not_found()
    return revision


@router.get(
    "/problems/{problem_id}/revisions/{number}/statement.md",
    response_class=Response,
    responses={200: {"content": {"text/markdown": {"schema": {"type": "string", "format": "binary"}}}}},
)
def download_statement_markdown(problem_id: UUID, number: int, actor: Actor, db: Db):
    """Export title + 描述/输入/输出/样例/提示 as an OJ-style Markdown attachment."""
    problem = owned(db, Problem, problem_id, actor.id)
    if not 1 <= number <= 2_147_483_647:
        raise not_found()
    revision = db.get(ProblemRevision, (problem_id, number))
    if revision is None:
        raise not_found()
    markdown = build_problem_markdown(title=problem.title, materials=revision.materials)
    payload = markdown.encode("utf-8")
    filename = safe_filename(problem.title)
    return Response(
        payload,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{filename}",
            "Cache-Control": "private",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/problems", response_model=list[ProblemInfo])
def list_problems(actor: Actor, db: Db, limit: Limit = 30, offset: Offset = 0):
    return db.scalars(select(Problem).where(Problem.owner_id == actor.id)
                      .order_by(Problem.created_at.desc(), Problem.id.desc()).limit(limit).offset(offset)).all()


@router.post("/conversations", status_code=201, response_model=ConversationInfo)
def create_conversation(body: NewConversation, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    def write():
        problem = owned(db, Problem, body.problem_id, actor.id)
        conversation = Conversation(owner_id=actor.id, problem_id=problem.id, title=body.title)
        db.add(conversation)
        db.flush()
        return ConversationInfo.model_validate(conversation)

    return idempotent(db, actor, "create_conversation", key, request, body, write)


@router.get("/conversations", response_model=list[ConversationInfo])
def list_conversations(actor: Actor, db: Db, limit: Limit = 30, offset: Offset = 0):
    return db.scalars(select(Conversation).where(Conversation.owner_id == actor.id)
                      .order_by(Conversation.created_at.desc(), Conversation.id.desc()).limit(limit).offset(offset)).all()


@router.get("/conversations/{conversation_id}", response_model=ConversationInfo)
def get_conversation(conversation_id: UUID, actor: Actor, db: Db):
    return owned(db, Conversation, conversation_id, actor.id)


@router.post("/conversations/{conversation_id}/messages", status_code=201, response_model=MessageInfo)
def send_message(conversation_id: UUID, body: NewMessage, actor: Actor, db: Db, request: Request,
                 key: IdempotencyKey):
    def write():
        owned(db, Conversation, conversation_id, actor.id, lock=True)
        message = append_message(db, conversation_id, "user", body.text)
        return MessageInfo.model_validate(message)

    return idempotent(db, actor, "send_message", key, request, body, write)


def append_message(db: Session, conversation_id: UUID, role: str, text: str, *,
                   choices: ChoicesBlock | None = None, thinking: str | None = None) -> Message:
    """Append while the caller holds the conversation row lock."""
    last = db.scalar(select(func.max(Message.seq)).where(Message.conversation_id == conversation_id))
    blocks = []
    if thinking and thinking.strip():
        blocks.append({"type": "thinking", "markdown": thinking.strip()[:16_000]})
    blocks.append({"type": "text", "markdown": text})
    if choices is not None:
        blocks.append(choices.model_dump(mode="json"))
    message = Message(conversation_id=conversation_id, seq=(last or 0) + 1, role=role, blocks=blocks)
    db.add(message)
    db.flush()
    return message


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageInfo])
def list_messages(conversation_id: UUID, actor: Actor, db: Db, after: Cursor = 0, limit: Limit = 30):
    owned(db, Conversation, conversation_id, actor.id)
    return db.scalars(select(Message).where(Message.conversation_id == conversation_id, Message.seq > after)
                      .order_by(Message.seq).limit(limit)).all()


@router.get("/conversations/{conversation_id}/message-window", response_model=MessageWindow)
def message_window(conversation_id: UUID, actor: Actor, db: Db, before: Cursor | None = None, limit: Limit = 40):
    owned(db, Conversation, conversation_id, actor.id)
    query = select(Message).where(Message.conversation_id == conversation_id)
    if before is not None:
        query = query.where(Message.seq < before)
    newest_first = db.scalars(query.order_by(Message.seq.desc()).limit(limit + 1)).all()
    return MessageWindow(messages=[MessageInfo.model_validate(message) for message in reversed(newest_first[:limit])],
                         has_older=len(newest_first) > limit)
