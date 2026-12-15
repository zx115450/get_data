from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint,
    Index, Integer, String, Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .workflow.state import ACTIVE, STAGES, TERMINAL


class Base(DeclarativeBase):
    pass


class Created:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(Base, Created):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('user', 'admin')", name="ck_users_role"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    tenant: Mapped[str] = mapped_column(String(64), server_default="default", index=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(8), server_default="user")
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class SessionRecord(Base, Created):
    __tablename__ = "sessions"

    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ServiceAccount(Base, Created):
    __tablename__ = "service_accounts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(64))
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class PublicGuideVersion(Base, Created):
    __tablename__ = "public_guide_versions"
    __table_args__ = (CheckConstraint("revision = encode(sha256(convert_to(document, 'UTF8')), 'hex')",
                                      name="ck_public_guide_content_digest"),)

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision: Mapped[str] = mapped_column(String(64), primary_key=True)
    document: Mapped[str] = mapped_column(Text)


class LoginBucket(Base):
    __tablename__ = "login_buckets"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    window: Mapped[int] = mapped_column(BigInteger)
    count: Mapped[int] = mapped_column(Integer)


class AuditLog(Base, Created):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    target_id: Mapped[UUID | None]
    request_id: Mapped[str | None] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(40))
    result: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(300))


class Problem(Base, Created):
    __tablename__ = "problems"
    __table_args__ = (UniqueConstraint("id", "owner_id", name="uq_problems_id_owner"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    current_revision: Mapped[int] = mapped_column(Integer)


class ProblemRevision(Base, Created):
    __tablename__ = "problem_revisions"

    problem_id: Mapped[UUID] = mapped_column(ForeignKey("problems.id"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    materials: Mapped[dict] = mapped_column(JSONB)
    digest: Mapped[str] = mapped_column(String(64))


class Conversation(Base, Created):
    __tablename__ = "conversations"
    __table_args__ = (
        ForeignKeyConstraint(["problem_id", "owner_id"], ["problems.id", "problems.owner_id"]),
        UniqueConstraint("id", "problem_id", "owner_id", name="uq_conversations_scope"),
        Index("ix_conversations_owner_order", "owner_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    problem_id: Mapped[UUID]
    title: Mapped[str] = mapped_column(String(160))


class WorkspaceContextRevision(Base, Created):
    __tablename__ = "workspace_context_revisions"
    __table_args__ = (
        ForeignKeyConstraint(["conversation_id", "problem_id", "owner_id"],
                             ["conversations.id", "conversations.problem_id", "conversations.owner_id"]),
        ForeignKeyConstraint(["problem_id", "input_revision"], ["problem_revisions.problem_id", "problem_revisions.number"]),
        CheckConstraint("version >= 1", name="ck_workspace_context_version"),
        CheckConstraint("char_length(text) <= 2400", name="ck_workspace_context_length"),
    )

    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    input_revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[UUID]
    problem_id: Mapped[UUID]
    text: Mapped[str] = mapped_column(Text)


class PersonalMemory(Base, Created):
    __tablename__ = "personal_memories"
    __table_args__ = (
        CheckConstraint("category IN ('preference', 'behavior', 'knowledge')", name="ck_memory_category"),
        CheckConstraint("char_length(text) BETWEEN 1 AND 2400", name="ck_memory_length"),
        CheckConstraint("version >= 1", name="ck_memory_version"),
        Index("ix_memory_owner_order", "owner_id", "created_at", "id"),
        Index("ix_memory_category_order", "owner_id", "category", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    category: Mapped[str] = mapped_column(String(16))
    text: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Message(Base, Created):
    __tablename__ = "messages"

    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.id"), primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    role: Mapped[str] = mapped_column(String(12))
    blocks: Mapped[list[dict]] = mapped_column(JSONB)


class ModelConfigRevision(Base, Created):
    __tablename__ = "model_config_revisions"
    __table_args__ = (
        CheckConstraint("max_calls BETWEEN 1 AND 5", name="ck_model_config_max_calls"),
        CheckConstraint("max_output_tokens BETWEEN 1 AND 100000", name="ck_model_config_max_tokens"),
        CheckConstraint("(owner_id IS NULL AND base_url IS NULL AND encrypted_api_key IS NULL) OR "
                        "(owner_id IS NOT NULL AND provider = 'openai-compatible' "
                        "AND base_url IS NOT NULL AND encrypted_api_key IS NOT NULL)", name="ck_model_config_credentials"),
        Index("ix_model_config_owner_revision", "owner_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(160))
    max_calls: Mapped[int] = mapped_column(Integer)
    max_output_tokens: Mapped[int] = mapped_column(Integer)
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    base_url: Mapped[str | None] = mapped_column(String(512))
    encrypted_api_key: Mapped[str | None] = mapped_column(Text)


class AskTurn(Base, Created):
    __tablename__ = "ask_turns"
    __table_args__ = (
        ForeignKeyConstraint(["conversation_id", "problem_id", "owner_id"],
                             ["conversations.id", "conversations.problem_id", "conversations.owner_id"]),
        ForeignKeyConstraint(["problem_id", "input_revision"],
                             ["problem_revisions.problem_id", "problem_revisions.number"]),
        ForeignKeyConstraint(["conversation_id", "user_seq"], ["messages.conversation_id", "messages.seq"]),
        ForeignKeyConstraint(["conversation_id", "assistant_seq"], ["messages.conversation_id", "messages.seq"]),
        ForeignKeyConstraint(["conversation_id", "input_revision", "workspace_context_version"],
                             ["workspace_context_revisions.conversation_id", "workspace_context_revisions.input_revision",
                              "workspace_context_revisions.version"], name="fk_ask_workspace_context"),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="ck_ask_status"),
        Index("uq_ask_active", "conversation_id", unique=True, postgresql_where=text("status IN ('queued', 'running')")),
        Index("ix_ask_history", "conversation_id", "user_seq"),
        Index("ix_ask_queue", "created_at", "id", postgresql_where=text("status = 'queued'")),
        Index("ix_ask_usage_owner", "owner_id", postgresql_where=text("dispatched_at IS NOT NULL")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID]
    problem_id: Mapped[UUID]
    owner_id: Mapped[UUID]
    input_revision: Mapped[int] = mapped_column(Integer)
    config_revision: Mapped[int] = mapped_column(ForeignKey("model_config_revisions.id"))
    workspace_context_version: Mapped[int | None] = mapped_column(Integer)
    include_history: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    user_seq: Mapped[int] = mapped_column(BigInteger)
    assistant_seq: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(12))
    draft_text: Mapped[str] = mapped_column(Text, server_default="")
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_id: Mapped[str | None] = mapped_column(String(32))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    authorized_input_digest: Mapped[str | None] = mapped_column(String(64))
    prompt_revision: Mapped[str | None] = mapped_column(String(64))
    knowledge_refs: Mapped[list[str] | None] = mapped_column(JSONB)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger)
    error_code: Mapped[str | None] = mapped_column(String(40))


class Run(Base, Created):
    __tablename__ = "runs"
    __table_args__ = (
        ForeignKeyConstraint(["conversation_id", "problem_id", "owner_id"],
                             ["conversations.id", "conversations.problem_id", "conversations.owner_id"]),
        ForeignKeyConstraint(["problem_id", "input_revision"],
                             ["problem_revisions.problem_id", "problem_revisions.number"]),
        CheckConstraint(f"status IN {ACTIVE + TERMINAL}", name="ck_runs_status"),
        CheckConstraint(f"stage IN {STAGES}", name="ck_runs_stage"),
        CheckConstraint("(execution_mode = 'preview' AND config_revision IS NULL AND planning_scope IS NULL) OR "
                        "(execution_mode = 'record_only' AND config_revision IS NOT NULL AND planning_scope IS NULL) OR "
                        "(execution_mode = 'planning' AND config_revision IS NOT NULL AND planning_scope IS NOT NULL)",
                        name="ck_runs_mode"),
        CheckConstraint("execution_mode <> 'planning' OR stage IN ('S1', 'S2')", name="ck_planning_stage"),
        Index("uq_runs_one_active_per_conversation", "conversation_id", unique=True,
              postgresql_where=text(f"status IN {ACTIVE}")),
        Index("ix_runs_preview_queue", "created_at", "id", unique=False,
              postgresql_where=text("execution_mode = 'preview' AND status = 'QUEUED'")),
        Index("ix_runs_conversation_order", "conversation_id", "created_at", "id"),
        Index("ix_planning_usage_owner", "owner_id", postgresql_where=text("execution_mode = 'planning'")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    conversation_id: Mapped[UUID]
    problem_id: Mapped[UUID]
    input_revision: Mapped[int] = mapped_column(Integer)
    config_revision: Mapped[int | None] = mapped_column(ForeignKey("model_config_revisions.id"))
    goal: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24))
    stage: Mapped[str] = mapped_column(String(2))
    version: Mapped[int] = mapped_column(Integer)
    last_event_seq: Mapped[int] = mapped_column(BigInteger)
    execution_mode: Mapped[str] = mapped_column(String(16), server_default="record_only")
    attempt_no: Mapped[int] = mapped_column(Integer, server_default="0")
    resume_status: Mapped[str | None] = mapped_column(String(24))
    plan_revision: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(40))
    planning_scope: Mapped[str | None] = mapped_column(String(40))


class RunAskSource(Base):
    __tablename__ = "run_ask_sources"

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    turn_id: Mapped[UUID] = mapped_column(ForeignKey("ask_turns.id"))


class StageAttempt(Base, Created):
    __tablename__ = "stage_attempts"
    __table_args__ = (Index("ix_stage_attempts_run_stage", "run_id", "stage"),)

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    stage: Mapped[str] = mapped_column(String(2))
    status: Mapped[str] = mapped_column(String(24))
    dependency_digest: Mapped[str] = mapped_column(String(64))
    lease_token: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(40))


class PlanningCall(Base, Created):
    __tablename__ = "planning_calls"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "attempt_no"], ["stage_attempts.run_id", "stage_attempts.number"]),
        CheckConstraint("status IN ('RESERVED', 'SENDING', 'RETURNED', 'UNKNOWN', 'NOT_SENT')", name="ck_planning_call_status"),
    )

    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    attempt_no: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    prompt_revision: Mapped[str | None] = mapped_column(String(64))
    knowledge_refs: Mapped[list[str] | None] = mapped_column(JSONB)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger)
    feedback: Mapped[list[str] | None] = mapped_column(JSONB)


class Checkpoint(Base, Created):
    __tablename__ = "checkpoints"
    __table_args__ = (ForeignKeyConstraint(["run_id", "attempt_no"], ["stage_attempts.run_id", "stage_attempts.number"]),)

    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    stage: Mapped[str] = mapped_column(String(2), primary_key=True)
    attempt_no: Mapped[int] = mapped_column(Integer)
    dependency_digest: Mapped[str] = mapped_column(String(64))
    digest: Mapped[str] = mapped_column(String(64))
    output: Mapped[dict] = mapped_column(JSONB)


class PlanRevision(Base, Created):
    __tablename__ = "plan_revisions"

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan: Mapped[dict] = mapped_column(JSONB)
    digest: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)


class Decision(Base, Created):
    __tablename__ = "decisions"
    __table_args__ = (
        Index("uq_decisions_one_pending", "run_id", unique=True, postgresql_where=text("status = 'PENDING'")),
        Index("ix_decisions_run_order", "run_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"))
    stage: Mapped[str] = mapped_column(String(2))
    kind: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(16))
    input_revision: Mapped[int] = mapped_column(Integer)
    plan_revision: Mapped[int | None] = mapped_column(Integer)
    config_revision: Mapped[int | None] = mapped_column(Integer)
    fingerprint: Mapped[str] = mapped_column(String(64))
    card: Mapped[dict] = mapped_column(JSONB)
    response: Mapped[dict | None] = mapped_column(JSONB)
    answered_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunEvent(Base, Created):
    __tablename__ = "run_events"

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(40))
    request_id: Mapped[str | None] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSONB)


class IdempotencyRecord(Base, Created):
    __tablename__ = "idempotency_records"

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    operation: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict | None] = mapped_column(JSONB)
