"""Account-scoped metering of attempted model calls, based on provider-reported usage."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import Numeric, Select, cast, func, literal, or_, select, union_all

from .http import Actor, Admin, Db
from .models import AskTurn, ModelConfigRevision, PlanningCall, Run, User
from .workspace import Limit, Offset

router = APIRouter(tags=["usage"])


class Usage(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    unknown_calls: int = 0


class ModelUsage(Usage):
    model: str
    kind: Literal["ask", "plan"]


class PersonalUsage(BaseModel):
    totals: Usage
    models: list[ModelUsage]


class AccountUsage(Usage):
    user_id: UUID
    username: str
    role: Literal["user", "admin"]
    enabled: bool


class AdminUsage(BaseModel):
    users: list[AccountUsage]
    total_users: int


def _usage_rows(owner_ids: list[UUID] | Select):
    ask = select(AskTurn.owner_id, AskTurn.config_revision, literal("ask").label("kind"),
                 AskTurn.input_tokens, AskTurn.output_tokens, AskTurn.total_tokens).where(
        AskTurn.owner_id.in_(owner_ids), AskTurn.dispatched_at.is_not(None))
    plan = select(Run.owner_id, Run.config_revision, literal("plan").label("kind"),
                  PlanningCall.input_tokens, PlanningCall.output_tokens, PlanningCall.total_tokens
                  ).join(PlanningCall, PlanningCall.run_id == Run.id).where(
        Run.owner_id.in_(owner_ids), Run.execution_mode == "planning",
        PlanningCall.status.in_(("SENDING", "UNKNOWN", "RETURNED")))
    return union_all(ask, plan).subquery()


def _counts(rows):
    # A provider may report just a total, just one side, a full breakdown, or no usage.
    total = func.coalesce(rows.total_tokens, cast(rows.input_tokens, Numeric) + rows.output_tokens)
    incomplete = or_(rows.input_tokens.is_(None), rows.output_tokens.is_(None))
    return (func.count().label("calls"),
            func.coalesce(func.sum(rows.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(rows.output_tokens), 0).label("output_tokens"),
            func.coalesce(func.sum(total), 0).label("total_tokens"),
            func.count().filter(incomplete).label("unknown_calls"))


@router.get("/me/usage", response_model=PersonalUsage)
def my_usage(actor: Actor, db: Db):
    calls = _usage_rows([actor.id])
    rows = db.execute(select(ModelConfigRevision.model, calls.c.kind, *_counts(calls.c)).select_from(calls)
                      .join(ModelConfigRevision, calls.c.config_revision == ModelConfigRevision.id)
                      .group_by(ModelConfigRevision.model, calls.c.kind)
                      .order_by(ModelConfigRevision.model, calls.c.kind)).mappings()
    models = [ModelUsage.model_validate(row) for row in rows]
    totals = Usage(**{field: sum(getattr(row, field) for row in models) for field in Usage.model_fields})
    return PersonalUsage(totals=totals, models=models)


@router.get("/admin/usage", response_model=AdminUsage)
def admin_usage(actor: Admin, db: Db, limit: Limit = 50, offset: Offset = 0):
    total = db.scalar(select(func.count()).select_from(User).where(User.tenant == actor.tenant))
    users = db.execute(select(User.id, User.username, User.role, User.enabled)
                       .where(User.tenant == actor.tenant)
                       .order_by(User.username, User.id).limit(limit).offset(offset)).all()
    measured = {}
    if users:
        calls = _usage_rows([user.id for user in users])
        rows = db.execute(select(calls.c.owner_id, *_counts(calls.c)).group_by(calls.c.owner_id)).mappings()
        measured = {row["owner_id"]: Usage.model_validate(row) for row in rows}
    return AdminUsage(total_users=total, users=[
        AccountUsage(user_id=user.id, username=user.username, role=user.role, enabled=user.enabled,
                     **measured.get(user.id, Usage()).model_dump()) for user in users])
