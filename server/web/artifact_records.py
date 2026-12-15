from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer,
                        LargeBinary, String, UniqueConstraint, func, text)
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, Created


class RunArtifact(Base, Created):
    __tablename__ = "run_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "plan_revision"], ["plan_revisions.run_id", "plan_revisions.number"]),
        UniqueConstraint("run_id", "plan_revision", "kind", name="uq_run_artifact"),
        CheckConstraint("kind IN ('range.json', 'generation-kit.zip')", name="ck_artifact_kind"),
        CheckConstraint("size_bytes BETWEEN 0 AND 4194304 AND sha256 ~ '^[0-9a-f]{64}$'",
                        name="ck_artifact_digest"),
        CheckConstraint("(backend = 'minio' AND payload IS NULL) OR "
                        "(backend = 'postgres' AND payload IS NOT NULL AND octet_length(payload) = size_bytes "
                        "AND sha256 = encode(sha256(payload), 'hex'))", name="ck_artifact_storage"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID]
    plan_revision: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(32))
    backend: Mapped[str] = mapped_column(String(8))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str | None] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    payload: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)


class ArchiveJob(Base, Created):
    __tablename__ = "archive_jobs"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "plan_revision"], ["plan_revisions.run_id", "plan_revisions.number"]),
        CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name="ck_archive_status"),
        CheckConstraint("attempt >= 1", name="ck_archive_attempt"),
        Index("uq_archive_active", "run_id", "plan_revision", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
        Index("ix_archive_dispatch", "available_at", "id",
              postgresql_where=text("status = 'queued' AND published_at IS NULL")),
        Index("ix_archive_history", "run_id", "plan_revision", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID]
    plan_revision: Mapped[int]
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(12), server_default="queued")
    attempt: Mapped[int] = mapped_column(server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_id: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))
