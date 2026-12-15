"""Explicit personal memory management. The write receipts never contain the saved text."""
from datetime import datetime, timezone
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import defer

from .http import Actor, Db, IdempotencyKey, WebError, idempotent, not_found, version_conflict
from .models import PersonalMemory
from .schemas import Input, PositiveVersion, Text
from .workspace import Limit

router = APIRouter(prefix="/me/memories", tags=["personal-memory"])
Category = Literal["preference", "behavior", "knowledge"]


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("记忆内容不能为空白。")
    return value


class CreateMemory(Input):
    category: Category
    text: Annotated[Text, AfterValidator(_nonblank)] = Field(min_length=1, max_length=2400, repr=False)


class EditMemory(CreateMemory):
    expected_version: PositiveVersion


class ForgetMemory(Input):
    expected_version: PositiveVersion


class MemoryReceipt(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    version: int


class MemoryInfo(MemoryReceipt):
    category: Category
    text: str
    created_at: datetime
    updated_at: datetime


class Memories(BaseModel):
    items: list[MemoryInfo]
    next_before: str | None


def _owned(db, owner_id, memory_id, *, lock=False):
    statement = select(PersonalMemory).where(PersonalMemory.owner_id == owner_id, PersonalMemory.id == memory_id)
    row = db.scalar(statement.with_for_update() if lock else statement)
    if row is None:
        raise not_found()
    return row


def _cursor(row: MemoryInfo) -> str:
    stamp = row.created_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S.%f")
    return f"{stamp}_{row.id.hex}"


def _position(cursor: str) -> tuple[datetime, UUID]:
    try:
        stamp, item = cursor.split("_")
        if len(stamp) != 22 or len(item) != 32:
            raise ValueError
        return datetime.strptime(stamp, "%Y%m%dT%H%M%S.%f").replace(tzinfo=timezone.utc), UUID(hex=item)
    except ValueError:
        raise WebError(422, "INVALID_CURSOR", "记忆列表游标无效，请重新读取。") from None


def _key_digest(key: str) -> str:
    # Even a caller-supplied retry key copied from the note must not retain that text.
    return sha256(key.encode("ascii")).hexdigest()


def _cache_key(owner_id: UUID, memory_id: UUID, version: int) -> str:
    return f"memory:{owner_id}:{memory_id}:{version}"


def _read_memories(db, owner_id, statement):
    cache = db.info.get("context_cache")
    if cache is None or not cache.available:
        return [MemoryInfo.model_validate(row) for row in db.scalars(statement)]
    # Hold a shared row lock until the cache fill finishes. An older reader cannot
    # repopulate a forgotten version after the writer has committed and evicted it.
    rows = db.scalars(statement.options(defer(PersonalMemory.text)).with_for_update(read=True)).all()
    keys = {row.id: _cache_key(owner_id, row.id, row.version) for row in rows}

    def load(ids):
        return dict(db.execute(select(PersonalMemory.id, PersonalMemory.text).where(
            PersonalMemory.owner_id == owner_id, PersonalMemory.id.in_(ids))).all())

    texts = cache.read_texts(keys, load)
    return [MemoryInfo(id=r.id, version=r.version, category=r.category, created_at=r.created_at,
                       updated_at=r.updated_at, text=texts[r.id]) for r in rows]


def _evict_version(db, owner_id, memory_id, version):
    cache = db.info.get("context_cache")
    if cache is not None:
        cache.discard(_cache_key(owner_id, memory_id, version))


@router.get("", response_model=Memories)
def list_memories(actor: Actor, db: Db, category: Category | None = None, before: str | None = None, limit: Limit = 20):
    statement = select(PersonalMemory).where(PersonalMemory.owner_id == actor.id)
    if category is not None:
        statement = statement.where(PersonalMemory.category == category)
    if before is not None:
        date, item = _position(before)
        statement = statement.where(tuple_(PersonalMemory.created_at, PersonalMemory.id) < tuple_(date, item))
    rows = _read_memories(db, actor.id, statement.order_by(
        PersonalMemory.created_at.desc(), PersonalMemory.id.desc()).limit(limit + 1))
    page = rows[:limit]
    return Memories(items=page, next_before=_cursor(page[-1]) if len(rows) > limit else None)


@router.get("/{memory_id}", response_model=MemoryInfo)
def get_memory(memory_id: UUID, actor: Actor, db: Db):
    rows = _read_memories(db, actor.id, select(PersonalMemory).where(
        PersonalMemory.owner_id == actor.id, PersonalMemory.id == memory_id))
    if not rows:
        raise not_found()
    return rows[0]


@router.post("", status_code=201, response_model=MemoryReceipt)
def create_memory(body: CreateMemory, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    def write():
        row = PersonalMemory(owner_id=actor.id, category=body.category, text=body.text)
        db.add(row)
        db.flush()
        return MemoryReceipt.model_validate(row)

    return idempotent(db, actor, "create_memory", _key_digest(key), request, body, write)


@router.post("/{memory_id}", response_model=MemoryReceipt)
def edit_memory(memory_id: UUID, body: EditMemory, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    def write():
        row = _owned(db, actor.id, memory_id, lock=True)
        if row.version != body.expected_version or row.version == 2_147_483_647:
            raise version_conflict()
        row.category, row.text = body.category, body.text
        row.version += 1
        row.updated_at = func.clock_timestamp()
        db.flush()
        return MemoryReceipt.model_validate(row)

    receipt = idempotent(db, actor, "edit_memory", _key_digest(key), request, body, write)
    _evict_version(db, actor.id, memory_id, body.expected_version)
    return receipt


@router.post("/{memory_id}/forget", response_model=MemoryReceipt)
def forget_memory(memory_id: UUID, body: ForgetMemory, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    def write():
        row = _owned(db, actor.id, memory_id, lock=True)
        if row.version != body.expected_version:
            raise version_conflict()
        receipt = MemoryReceipt.model_validate(row)
        db.delete(row)
        return receipt

    receipt = idempotent(db, actor, "forget_memory", _key_digest(key), request, body, write)
    _evict_version(db, actor.id, memory_id, body.expected_version)
    return receipt
