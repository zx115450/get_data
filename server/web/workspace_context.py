"""User-edited context, versioned within one conversation and problem revision."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .http import Actor, Db, IdempotencyKey, idempotent, not_found, version_conflict
from .models import Conversation, Problem, ProblemRevision, WorkspaceContextRevision
from .schemas import Input, Text
from .workspace import owned

router = APIRouter(tags=["workspace"])
Revision = Annotated[int, Path(ge=1, le=2_147_483_647)]
PATH = "/conversations/{conversation_id}/revisions/{revision}/context"


class EditContext(Input):
    expected_version: int = Field(strict=True, ge=0, le=2_147_483_647)
    text: Text = Field(max_length=2400)


class ContextInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    version: int
    text: str


def read_context(db: Session, owner_id: UUID, conversation_id: UUID, input_revision: int,
                 version: int | None = None) -> ContextInfo | None:
    """Read the current note or the immutable version pinned to a submitted turn."""
    note = WorkspaceContextRevision
    scope = (note.owner_id == owner_id, note.conversation_id == conversation_id, note.input_revision == input_revision)
    query = select(note.version, note.text).where(*scope)
    cache = db.info.get("context_cache")
    if cache is None or not cache.available:
        if version is not None:
            query = query.where(note.version == version)
        row = db.execute(query.order_by(note.version.desc()).limit(1)).first()
        return ContextInfo.model_validate(row) if row else None
    if version is None:
        version = db.scalar(select(note.version).where(*scope).order_by(note.version.desc()).limit(1))
        if version is None:
            return None
    keys = {version: f"note:{owner_id}:{conversation_id}:{input_revision}:{version}"}
    texts = cache.read_texts(keys, lambda ids: dict(db.execute(query.where(note.version.in_(ids))).all()))
    return ContextInfo(version=version, text=texts[version]) if version in texts else None


@router.get(PATH, response_model=ContextInfo)
def get_context(conversation_id: UUID, revision: Revision, actor: Actor, db: Db):
    conversation = owned(db, Conversation, conversation_id, actor.id)
    exists = db.scalar(select(ProblemRevision.number).where(ProblemRevision.problem_id == conversation.problem_id,
                                                            ProblemRevision.number == revision))
    if exists is None:
        raise not_found()
    current = read_context(db, actor.id, conversation_id, revision)
    return current if current is not None else ContextInfo(version=0, text="")


@router.post(PATH, response_model=ContextInfo)
def save_context(conversation_id: UUID, revision: Revision, body: EditContext,
                 actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    def write():
        conversation = owned(db, Conversation, conversation_id, actor.id, lock=True)
        problem = owned(db, Problem, conversation.problem_id, actor.id, shared=True)
        if problem.current_revision != revision:
            raise version_conflict()
        note = WorkspaceContextRevision
        version = db.scalar(select(note.version).where(note.conversation_id == conversation_id,
                            note.input_revision == revision).order_by(note.version.desc()).limit(1)) or 0
        if body.expected_version != version or version == 2_147_483_647:
            raise version_conflict()
        snapshot = WorkspaceContextRevision(conversation_id=conversation_id, input_revision=revision, version=version + 1,
                                           owner_id=actor.id, problem_id=problem.id, text=body.text)
        db.add(snapshot)
        db.flush()
        return ContextInfo.model_validate(snapshot)

    return idempotent(db, actor, "save_workspace_context", key, request, body, write)
