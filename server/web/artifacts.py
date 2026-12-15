"""Version-pinned downloads of the files produced by an approved planning run."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pipeline.generation_kit import build_generation_kit
from storage.artifact_objects import MAX_ARTIFACT_BYTES, ArtifactIntegrityError, ArtifactStoreError, object_store
from .artifact_records import ArchiveJob, RunArtifact
from .config import WebSettings
from .http import Actor, Db, IdempotencyKey, WebError, idempotent, not_found, version_conflict
from .models import PlanRevision, ProblemRevision, Run
from .security import content_digest
from .workflow import service
from .workflow.contracts import DataPlan
from .workspace import owned

router = APIRouter(tags=["artifacts"])
ArtifactKind = Literal["range.json", "generation-kit.zip"]
MEDIA_TYPES = {"range.json": "application/json", "generation-kit.zip": "application/zip"}


class ArtifactInfo(BaseModel):
    kind: ArtifactKind
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    backend: Literal["on_demand", "postgres", "minio"]
    created_at: datetime | None
    download_path: str


class ArchiveStatus(BaseModel, from_attributes=True):
    id: UUID
    plan_revision: int
    status: Literal["queued", "running", "succeeded", "failed"]
    attempt: int
    error_code: str | None


class ArtifactCatalog(BaseModel):
    run_id: UUID
    plan_revision: int
    items: list[ArtifactInfo]
    archive_job: ArchiveStatus | None


class ArchiveRequest(BaseModel, extra="forbid"):
    plan_revision: int = Field(ge=1)


def _approved_plan(db: Session, run_id: UUID, owner_id: UUID) -> tuple[Run, DataPlan]:
    run = owned(db, Run, run_id, owner_id)
    if run.execution_mode != "planning" or run.status != "PLAN_READY":
        raise not_found()
    try:
        plan, _ = service.checked_plan(db, run)
    except service.WorkflowError as error:
        raise WebError(error.http_status, error.code, str(error)) from None
    return run, plan


def _build(db: Session, run: Run, plan: DataPlan, kind: ArtifactKind) -> bytes:
    assert plan.machine_range is not None and run.plan_revision is not None
    machine_range = plan.machine_range.model_dump(mode="json", exclude_none=True)
    if kind == "range.json":
        return JSONResponse(machine_range).body
    revision = db.get(ProblemRevision, (run.problem_id, run.input_revision))
    if revision is None or revision.digest != content_digest(revision.materials):
        raise WebError(409, "CHECKPOINT_INVALID", "题目资料完整性检查未通过，请新建运行。")
    return build_generation_kit(
        run_id=str(run.id), input_revision=run.input_revision, plan_revision=run.plan_revision,
        materials=revision.materials, machine_range=machine_range,
        plan=plan.model_dump(mode="json", exclude_none=True), goal=run.goal,
    )


def _records(run: Run):
    return select(RunArtifact).where(RunArtifact.run_id == run.id, RunArtifact.plan_revision == run.plan_revision)


def _key(run: Run, record: RunArtifact) -> str:
    return f"artifacts/v1/{run.owner_id}/{run.id}/{record.plan_revision}/{record.sha256}/{record.kind}"


def _storage_error(error: ArtifactStoreError) -> WebError:
    if isinstance(error, ArtifactIntegrityError):
        return WebError(503, "ARTIFACT_INTEGRITY_ERROR", "归档文件未通过完整性校验，请联系管理员。")
    return WebError(503, "ARTIFACT_UNAVAILABLE", "无法读取或保存归档文件，请稍后重试。", retryable=True)


def _materialize(db: Session, run: Run, plan: DataPlan, kind: ArtifactKind,
                 settings: WebSettings) -> tuple[RunArtifact, bytes | None]:
    lookup = _records(run).where(RunArtifact.kind == kind)
    existing = db.scalar(lookup)
    if existing is not None:
        return existing, None
    # Serialize first exports on this immutable plan revision. Other runs and downloads
    # of already archived files never wait for the object-store transfer.
    db.execute(select(PlanRevision.number).where(
        PlanRevision.run_id == run.id, PlanRevision.number == run.plan_revision,
    ).with_for_update()).one()
    existing = db.scalar(lookup)
    if existing is not None:
        return existing, None
    started = db.scalar(select(func.clock_timestamp()))
    payload = _build(db, run, plan, kind)
    if len(payload) > MAX_ARTIFACT_BYTES:
        raise WebError(413, "ARTIFACT_TOO_LARGE", "导出文件超过 4 MiB 限制。")
    digest = sha256(payload).hexdigest()
    try:
        store = object_store(settings)
        record = RunArtifact(
            run_id=run.id, plan_revision=run.plan_revision, kind=kind, sha256=digest, size_bytes=len(payload),
            backend="minio" if store is not None else "postgres", payload=None if store is not None else payload,
            request_id=db.info.get("request_id"), started_at=started,
        )
        if store is not None:
            key = _key(run, record)
            store.put(key, payload, size=len(payload), sha256=digest, content_type=MEDIA_TYPES[kind])
            payload = store.get(key, size=len(payload), sha256=digest)
        db.add(record)
        db.flush()
        return record, payload
    except ArtifactStoreError as error:
        raise _storage_error(error) from None


def _read(run: Run, record: RunArtifact, settings: WebSettings) -> bytes:
    try:
        if record.backend == "minio":
            store = object_store(settings)
            if store is None:
                raise ArtifactStoreError("Storage configuration required")
            return store.get(_key(run, record), size=record.size_bytes, sha256=record.sha256)
        payload = record.payload
        if payload is None or len(payload) != record.size_bytes or sha256(payload).hexdigest() != record.sha256:
            raise ArtifactIntegrityError("Stored bytes do not match metadata")
        return payload
    except ArtifactStoreError as error:
        raise _storage_error(error) from None


def _filename(kind: ArtifactKind, run_id: UUID) -> str:
    return "range.json" if kind == "range.json" else f"generation-kit-{run_id}.zip"


def _catalog(db: Session, run: Run, plan: DataPlan) -> ArtifactCatalog:
    records = {record.kind: record for record in db.scalars(_records(run))}
    items = []
    for kind, media_type in MEDIA_TYPES.items():
        record = records.get(kind)
        if record:
            size, digest = record.size_bytes, record.sha256
        else:
            payload = _build(db, run, plan, kind)
            size, digest = len(payload), sha256(payload).hexdigest()
        items.append(ArtifactInfo(
            kind=kind, filename=_filename(kind, run.id), media_type=media_type, size_bytes=size, sha256=digest,
            backend=record.backend if record else "on_demand", created_at=record.created_at if record else None,
            download_path=f"/api/v1/runs/{run.id}/{kind}",
        ))
    latest = db.scalar(select(ArchiveJob).where(
        ArchiveJob.run_id == run.id, ArchiveJob.plan_revision == run.plan_revision,
    ).order_by(ArchiveJob.created_at.desc(), ArchiveJob.id.desc()).limit(1))
    return ArtifactCatalog(run_id=run.id, plan_revision=run.plan_revision, items=items, archive_job=latest)


@router.get("/runs/{run_id}/artifacts", response_model=ArtifactCatalog)
def list_artifacts(run_id: UUID, actor: Actor, db: Db):
    run, plan = _approved_plan(db, run_id, actor.id)
    return _catalog(db, run, plan)


@router.post("/runs/{run_id}/artifacts/archive", response_model=ArchiveStatus, status_code=202)
def archive_artifacts(run_id: UUID, body: ArchiveRequest, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    run, _ = _approved_plan(db, run_id, actor.id)
    if body.plan_revision != run.plan_revision:
        raise version_conflict()

    def enqueue() -> ArchiveStatus:
        # Serialize simultaneous submissions, without waiting for object storage.
        db.execute(select(Run.id).where(Run.id == run.id).with_for_update(key_share=True)).one()
        job = db.scalar(select(ArchiveJob).where(
            ArchiveJob.run_id == run.id, ArchiveJob.plan_revision == body.plan_revision,
            ArchiveJob.status.in_(("queued", "running")),
        ))
        if job is None:
            job = ArchiveJob(run_id=run.id, owner_id=actor.id, plan_revision=body.plan_revision,
                             request_id=db.info.get("request_id"))
            db.add(job)
            db.flush()
        return ArchiveStatus.model_validate(job)

    return idempotent(db, actor, "enqueue_archive", key, request, body, enqueue)


@router.get("/runs/{run_id}/artifacts/archive/{job_id}", response_model=ArchiveStatus)
def archive_status(run_id: UUID, job_id: UUID, actor: Actor, db: Db):
    job = db.scalar(select(ArchiveJob).where(ArchiveJob.run_id == run_id, ArchiveJob.id == job_id,
                                             ArchiveJob.owner_id == actor.id))
    if job is None:
        raise not_found()
    return job


def store_approved_files(db: Session, job: ArchiveJob, settings) -> None:
    run, plan = _approved_plan(db, job.run_id, job.owner_id)
    if run.plan_revision != job.plan_revision:
        raise version_conflict()
    for kind in MEDIA_TYPES:
        record, payload = _materialize(db, run, plan, kind, settings)
        if payload is None:
            _read(run, record, settings)


def _download(db: Session, run_id: UUID, owner_id: UUID, kind: ArtifactKind, settings: WebSettings) -> Response:
    run, plan = _approved_plan(db, run_id, owner_id)
    record, payload = _materialize(db, run, plan, kind, settings)
    if payload is None:
        payload = _read(run, record, settings)
    db.commit()
    return Response(payload, media_type=MEDIA_TYPES[kind], headers={
        "Content-Disposition": f'attachment; filename="{_filename(kind, run_id)}"',
        "Cache-Control": "private", "X-Content-Type-Options": "nosniff",
        "ETag": f'"{record.sha256}"', "X-Content-SHA256": record.sha256,
    })


@router.get("/runs/{run_id}/range.json", response_class=JSONResponse)
def download_range(run_id: UUID, actor: Actor, db: Db, request: Request):
    return _download(db, run_id, actor.id, "range.json", request.app.state.settings)


@router.get("/runs/{run_id}/generation-kit.zip", response_class=Response,
            responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
def download_generation_kit(run_id: UUID, actor: Actor, db: Db, request: Request):
    return _download(db, run_id, actor.id, "generation-kit.zip", request.app.state.settings)
