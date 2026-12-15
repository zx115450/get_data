from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, String, Text, func, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, Created


class GenerationJob(Base, Created):
    __tablename__ = "generation_jobs"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "plan_revision"], ["plan_revisions.run_id", "plan_revisions.number"]),
        CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name="ck_generation_status"),
        CheckConstraint("attempt >= 1", name="ck_generation_attempt"),
        CheckConstraint("generator_suffix IN ('.py', '.cpp') AND validator_suffix IN ('.py', '.cpp')",
                        name="ck_generation_suffix"),
        CheckConstraint("generator_sha256 ~ '^[0-9a-f]{64}$' AND validator_sha256 ~ '^[0-9a-f]{64}$'",
                        name="ck_generation_source_digest"),
        CheckConstraint(
            "(status <> 'succeeded') OR ("
            "report IS NOT NULL AND ("
            "(data_sha256 ~ '^[0-9a-f]{64}$' AND data_size_bytes BETWEEN 1 AND 536870912) OR "
            "(report ? 'entry' AND report->>'entry' IN ('generator', 'validator'))"
            "))",
            name="ck_generation_result",
        ),
        CheckConstraint(
            "char_length(generator_source) BETWEEN 1 AND 128000 AND "
            "char_length(validator_source) BETWEEN 1 AND 128000",
            name="ck_generation_source_size",
        ),
        Index("uq_generation_active", "run_id", "plan_revision", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
        Index("ix_generation_dispatch", "available_at", "id",
              postgresql_where=text("status = 'queued'")),
        Index("ix_generation_publish", "available_at", "id",
              postgresql_where=text("status = 'queued' AND published_at IS NULL")),
        Index("ix_generation_history", "run_id", "plan_revision", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID]
    plan_revision: Mapped[int] = mapped_column(Integer)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(12), server_default="queued")
    attempt: Mapped[int] = mapped_column(server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_id: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(String(512))
    generator_suffix: Mapped[str] = mapped_column(String(4))
    validator_suffix: Mapped[str] = mapped_column(String(4))
    generator_source: Mapped[str] = mapped_column(Text)
    validator_source: Mapped[str] = mapped_column(Text)
    generator_sha256: Mapped[str] = mapped_column(String(64))
    validator_sha256: Mapped[str] = mapped_column(String(64))
    report: Mapped[dict | None] = mapped_column(JSONB)
    data_sha256: Mapped[str | None] = mapped_column(String(64))
    data_size_bytes: Mapped[int | None] = mapped_column(Integer)
