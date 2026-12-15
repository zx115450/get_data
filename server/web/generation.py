"""Enqueue sandbox generation of data.zip for an approved plan, then poll and download."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_serializer
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auto_programs import can_auto_fill, is_auto_fill_pending, placeholder_programs
from .stage_dossier import continuation_block, real_source
from .config import WebSettings
from .generation_records import GenerationJob
from .http import Actor, Db, IdempotencyKey, WebError, idempotent, not_found, version_conflict
from .models import Problem, ProblemRevision, Run
from .security import content_digest
from .workflow import service
from .workspace import owned

router = APIRouter(tags=["generation"])

MAX_DATA_BYTES = 536_870_912  # 512 MiB


class GenerationRequest(BaseModel, extra="forbid"):
    plan_revision: int = Field(ge=1)
    entry: Literal["generator", "validator", "pack"] | None = None

    @model_serializer(mode="wrap")
    def canonical_request(self, handler):
        body = handler(self)
        if self.entry is None:
            body.pop("entry", None)
        return body


class TuneRequest(BaseModel, extra="forbid"):
    target: Literal["generator", "validator", "checker"]


class GenerationStatus(BaseModel, from_attributes=True):
    id: UUID
    plan_revision: int
    status: Literal["queued", "running", "succeeded", "failed"]
    attempt: int
    error_code: str | None
    error_message: str | None = None
    generator_sha256: str
    validator_sha256: str
    generator_suffix: str | None = None
    validator_suffix: str | None = None
    data_sha256: str | None = None
    data_size_bytes: int | None = None
    report: dict | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    download_path: str | None = None


class PackDownload(BaseModel):
    """One succeeded data.zip kept for the conversation (stable download by job id)."""
    id: UUID
    run_id: UUID
    plan_revision: int
    version: int
    created_at: datetime
    data_sha256: str
    data_size_bytes: int | None = None
    count: int | None = None
    download_path: str


class GenerationCatalog(BaseModel):
    run_id: UUID
    plan_revision: int
    input_revision: int
    language: Literal["cpp", "python"]
    generator_name: str
    validator_name: str
    programs_ready: bool
    generator_ready: bool = False
    validator_ready: bool = False
    programs_revision: int | None = None
    missing_programs: list[str] = Field(default_factory=list)
    latest_revision: int
    latest_programs_ready: bool = False
    auto_fill_available: bool = False
    job: GenerationStatus | None
    packs: list[PackDownload] = Field(default_factory=list)


def _approved_plan(db: Session, run_id: UUID, owner_id: UUID):
    run = owned(db, Run, run_id, owner_id)
    if run.execution_mode != "planning" or run.status != "PLAN_READY":
        raise not_found()
    try:
        plan, _ = service.checked_plan(db, run)
    except service.WorkflowError as error:
        raise WebError(error.http_status, error.code, str(error)) from None
    return run, plan


def program_names(language: str) -> tuple[str, str]:
    if language == "cpp":
        return "gen.cpp", "validator.cpp"
    if language == "python":
        return "gen.py", "validate.py"
    raise WebError(409, "MATERIALS_INCOMPLETE", "题目资料语言无效。")


def ensure_materials(db: Session, run: Run) -> dict:
    revision = db.get(ProblemRevision, (run.problem_id, run.input_revision))
    if revision is None or revision.digest != content_digest(revision.materials):
        raise WebError(409, "CHECKPOINT_INVALID", "题目资料完整性检查未通过，请新建运行。")
    materials = revision.materials
    if materials.get("language") not in {"cpp", "python"} or not str(materials.get("standard_source", "")).strip():
        raise WebError(409, "MATERIALS_INCOMPLETE", "题目资料缺少可用的标程。")
    return materials


def ensure_programs(materials: dict) -> tuple[str, str, str]:
    """Resolve gen/validator sources and the suffix implied by materials.language."""
    language = materials["language"]
    suffix = ".cpp" if language == "cpp" else ".py"
    generator = str(materials.get("generator_source", ""))
    validator = str(materials.get("validator_source", ""))
    if not generator.strip() or not validator.strip():
        gen_name, val_name = program_names(language)
        raise WebError(
            409, "MATERIALS_INCOMPLETE",
            f"题目资料缺少生成器或校验器，请先在「编辑资料」中填写 {gen_name} / {val_name} 对应源码。",
        )
    if "\x00" in generator or "\x00" in validator:
        raise WebError(422, "INVALID_INPUT", "生成器或校验器源码包含非法字符。")
    return suffix, generator, validator


def _programs_from(materials: dict) -> tuple[str, str, str] | None:
    if materials.get("language") not in {"cpp", "python"}:
        return None
    if _program_gaps(materials, materials["language"]):
        return None
    return ensure_programs(materials)


def resolve_programs(db: Session, run: Run, materials: dict) -> tuple[int, str, str, str]:
    """Prefer gen/validator on the run's materials; else reuse the problem's latest revision."""
    bound = _programs_from(materials)
    if bound is not None:
        return run.input_revision, *bound
    problem = db.get(Problem, run.problem_id)
    latest_number = problem.current_revision if problem is not None else run.input_revision
    if latest_number != run.input_revision:
        latest = db.get(ProblemRevision, (run.problem_id, latest_number))
        if latest is not None and latest.materials.get("language") == materials.get("language"):
            fallback = _programs_from(latest.materials)
            if fallback is not None:
                return latest_number, *fallback
    language = materials["language"]
    gen_name, val_name = program_names(language)
    raise WebError(
        409, "MATERIALS_INCOMPLETE",
        f"题目资料缺少生成器或校验器，请填写 {gen_name} / {val_name}，或配置个人模型后让系统在生成时自动补齐。",
    )


def _status(job: GenerationJob) -> GenerationStatus:
    download = None
    if job.status == "succeeded" and job.data_sha256:
        download = f"/api/v1/runs/{job.run_id}/generation/{job.id}/data.zip"
    return GenerationStatus(
        id=job.id, plan_revision=job.plan_revision, status=job.status, attempt=job.attempt,
        error_code=job.error_code, error_message=job.error_message,
        generator_sha256=job.generator_sha256, validator_sha256=job.validator_sha256,
        generator_suffix=job.generator_suffix, validator_suffix=job.validator_suffix,
        data_sha256=job.data_sha256, data_size_bytes=job.data_size_bytes, report=job.report,
        created_at=job.created_at, started_at=job.started_at, finished_at=job.finished_at,
        download_path=download,
    )


def data_path(settings: WebSettings, owner_id: UUID, job_id: UUID) -> Path:
    root = settings.generation_dir
    assert root is not None
    return root / str(owner_id) / str(job_id) / "data.zip"


def _pack_count(report: object) -> int | None:
    if not isinstance(report, dict):
        return None
    count = report.get("count")
    return count if isinstance(count, int) and count > 0 else None


def conversation_packs(db: Session, *, conversation_id: UUID, owner_id: UUID,
                       limit: int = 100) -> list[PackDownload]:
    """List succeeded data.zip packs for a conversation, oldest first then versioned."""
    jobs = db.scalars(
        select(GenerationJob)
        .join(Run, Run.id == GenerationJob.run_id)
        .where(
            Run.conversation_id == conversation_id,
            GenerationJob.owner_id == owner_id,
            GenerationJob.status == "succeeded",
            GenerationJob.data_sha256.is_not(None),
        )
        .order_by(GenerationJob.created_at.asc(), GenerationJob.id.asc())
        .limit(limit)
    ).all()
    packs: list[PackDownload] = []
    for index, job in enumerate(jobs, start=1):
        assert job.data_sha256 is not None
        packs.append(PackDownload(
            id=job.id,
            run_id=job.run_id,
            plan_revision=job.plan_revision,
            version=index,
            created_at=job.created_at,
            data_sha256=job.data_sha256,
            data_size_bytes=job.data_size_bytes,
            count=_pack_count(job.report),
            download_path=f"/api/v1/runs/{job.run_id}/generation/{job.id}/data.zip",
        ))
    return packs


def _optional_programs(db: Session, run: Run, materials: dict) -> tuple[str, str, str]:
    """Return stored sources, using a later revision of the same language when this one is blank."""
    language = materials["language"]
    suffix = ".cpp" if language == "cpp" else ".py"
    generator = str(materials.get("generator_source") or "")
    validator = str(materials.get("validator_source") or "")
    problem = db.get(Problem, run.problem_id)
    latest_number = problem.current_revision if problem is not None else run.input_revision
    if latest_number != run.input_revision:
        latest = db.get(ProblemRevision, (run.problem_id, latest_number))
        if latest is not None and latest.materials.get("language") == language:
            if not real_source(generator):
                generator = str(latest.materials.get("generator_source") or "")
            if not real_source(validator):
                validator = str(latest.materials.get("validator_source") or "")
    if is_auto_fill_pending(generator):
        generator = ""
    if is_auto_fill_pending(validator):
        validator = ""
    return suffix, generator, validator


def _program_gaps(materials: dict, language: str) -> list[str]:
    gen_name, val_name = program_names(language)
    missing: list[str] = []
    if not str(materials.get("generator_source", "")).strip():
        missing.append(gen_name)
    if not str(materials.get("validator_source", "")).strip():
        missing.append(val_name)
    return missing


@router.get("/runs/{run_id}/generation", response_model=GenerationCatalog)
def latest_generation(run_id: UUID, actor: Actor, db: Db):
    run, _ = _approved_plan(db, run_id, actor.id)
    materials = ensure_materials(db, run)
    language = materials["language"]
    gen_name, val_name = program_names(language)
    bound_missing = _program_gaps(materials, language)
    problem = db.get(Problem, run.problem_id)
    latest_revision = problem.current_revision if problem is not None else run.input_revision
    latest_ready = False
    programs_revision: int | None = None
    if not bound_missing:
        programs_revision = run.input_revision
    if latest_revision != run.input_revision:
        latest = db.get(ProblemRevision, (run.problem_id, latest_revision))
        latest_ready = bool(
            latest is not None
            and latest.materials.get("language") == language
            and not _program_gaps(latest.materials, language)
        )
        if programs_revision is None and latest_ready:
            programs_revision = latest_revision
    elif not bound_missing:
        latest_ready = True
    auto_fill = can_auto_fill(db, actor.id)
    ready = programs_revision is not None or auto_fill
    missing = [] if programs_revision is not None else bound_missing
    _, generator_source, validator_source = _optional_programs(db, run, materials)
    job = db.scalar(select(GenerationJob).where(
        GenerationJob.run_id == run.id, GenerationJob.plan_revision == run.plan_revision,
        GenerationJob.owner_id == actor.id,
    ).order_by(GenerationJob.created_at.desc(), GenerationJob.id.desc()).limit(1))
    packs = conversation_packs(db, conversation_id=run.conversation_id, owner_id=actor.id)
    return GenerationCatalog(
        run_id=run.id, plan_revision=run.plan_revision, input_revision=run.input_revision,
        language=language, generator_name=gen_name, validator_name=val_name,
        programs_ready=ready, generator_ready=real_source(generator_source),
        validator_ready=real_source(validator_source),
        programs_revision=programs_revision, missing_programs=missing,
        latest_revision=latest_revision, latest_programs_ready=latest_ready,
        auto_fill_available=auto_fill,
        job=_status(job) if job else None,
        packs=list(reversed(packs)),
    )


@router.post("/runs/{run_id}/generation", response_model=GenerationStatus, status_code=202)
def enqueue_generation(run_id: UUID, body: GenerationRequest, actor: Actor, db: Db,
                       request: Request, key: IdempotencyKey):
    run, _ = _approved_plan(db, run_id, actor.id)
    if body.plan_revision != run.plan_revision:
        raise version_conflict()
    materials = ensure_materials(db, run)
    report = None
    if body.entry is None:
        try:
            _, suffix, generator_source, validator_source = resolve_programs(db, run, materials)
        except WebError as error:
            if error.code != "MATERIALS_INCOMPLETE" or not can_auto_fill(db, actor.id):
                raise
            suffix, generator_source, validator_source = placeholder_programs(materials["language"])
    else:
        suffix, generator_source, validator_source = _optional_programs(db, run, materials)
        blocked = continuation_block(
            body.entry, language=materials["language"], standard=str(materials.get("standard_source") or ""),
            generator=generator_source, validator=validator_source, auto_fill=can_auto_fill(db, actor.id),
        )
        if blocked:
            raise WebError(409, "MATERIALS_INCOMPLETE", blocked)
        if body.entry == "generator":
            suffix, generator_source, validator_source = placeholder_programs(materials["language"])
        elif body.entry == "validator":
            suffix, _, placeholder = placeholder_programs(materials["language"])
            validator_source = placeholder
        else:
            suffix, generator_source, validator_source = ensure_programs({
                "language": materials["language"],
                "generator_source": generator_source,
                "validator_source": validator_source,
            })
        report = {"entry": body.entry}
    generator_digest = sha256(generator_source.encode("utf-8")).hexdigest()
    validator_digest = sha256(validator_source.encode("utf-8")).hexdigest()

    def enqueue() -> GenerationStatus:
        db.execute(select(Run.id).where(Run.id == run.id).with_for_update(key_share=True)).one()
        active = db.scalar(select(GenerationJob).where(
            GenerationJob.run_id == run.id, GenerationJob.plan_revision == body.plan_revision,
            GenerationJob.status.in_(("queued", "running")),
        ))
        if active is not None:
            return _status(active)
        job = GenerationJob(
            run_id=run.id, owner_id=actor.id, plan_revision=body.plan_revision,
            request_id=db.info.get("request_id"),
            generator_suffix=suffix,
            validator_suffix=suffix,
            generator_source=generator_source,
            validator_source=validator_source,
            generator_sha256=generator_digest,
            validator_sha256=validator_digest,
            report=report,
        )
        db.add(job)
        db.flush()
        return _status(job)

    return idempotent(db, actor, "enqueue_generation", key, request, body, enqueue)


@router.post("/runs/{run_id}/generation/{job_id}/tune", response_model=GenerationStatus, status_code=202)
def tune_generation(run_id: UUID, job_id: UUID, body: TuneRequest, actor: Actor, db: Db,
                    request: Request, key: IdempotencyKey):
    """Queue one user-approved rewrite of the generator or validator. Never starts by itself."""
    def apply() -> GenerationStatus:
        job = db.scalar(select(GenerationJob).where(
            GenerationJob.run_id == run_id, GenerationJob.id == job_id, GenerationJob.owner_id == actor.id,
        ).with_for_update())
        if job is None:
            raise not_found()
        if job.status in {"queued", "running"}:
            return _status(job)
        if job.status != "failed" or job.error_code != "PROGRAM_NEEDS_TUNE":
            raise WebError(409, "GENERATION_NOT_TUNABLE", "这次失败还不能微调。请先看生成错误，或重新生成。")
        active = db.scalar(select(GenerationJob).where(
            GenerationJob.run_id == run_id, GenerationJob.plan_revision == job.plan_revision,
            GenerationJob.status.in_(("queued", "running")),
        ))
        if active is not None:
            return _status(active)
        logged = ""
        checker_source = ""
        if isinstance(job.report, dict):
            logged = str(job.report.get("detail") or "")
            checker_source = str(job.report.get("checker_source") or "")
        if body.target == "checker" and not checker_source.strip():
            raise WebError(409, "GENERATION_NOT_TUNABLE", "还没有可修改的特殊判题程序。")
        report = {"tune": body.target, "failure": (logged or job.error_message or "")[:12_000]}
        if checker_source:
            report["checker_source"] = checker_source
        job.report = report
        job.status = "queued"
        job.error_code = None
        job.error_message = None
        job.started_at = None
        job.finished_at = None
        job.available_at = db.scalar(select(func.now()))
        job.published_at = None
        job.attempt += 1
        return _status(job)

    return idempotent(db, actor, "tune_generation", key, request, body, apply)


@router.get("/runs/{run_id}/generation/{job_id}", response_model=GenerationStatus)
def generation_status(run_id: UUID, job_id: UUID, actor: Actor, db: Db):
    job = db.scalar(select(GenerationJob).where(
        GenerationJob.run_id == run_id, GenerationJob.id == job_id, GenerationJob.owner_id == actor.id,
    ))
    if job is None:
        raise not_found()
    return _status(job)


@router.get("/runs/{run_id}/generation/{job_id}/data.zip",
            responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
def download_generation(run_id: UUID, job_id: UUID, actor: Actor, db: Db, request: Request):
    job = db.scalar(select(GenerationJob).where(
        GenerationJob.run_id == run_id, GenerationJob.id == job_id, GenerationJob.owner_id == actor.id,
    ))
    if job is None or job.status != "succeeded" or not job.data_sha256 or not job.data_size_bytes:
        raise not_found()
    path = data_path(request.app.state.settings, job.owner_id, job.id)
    if not path.is_file():
        raise WebError(503, "GENERATION_UNAVAILABLE", "生成结果暂不可读，请稍后重试。", retryable=True)
    size = path.stat().st_size
    if size != job.data_size_bytes:
        raise WebError(503, "GENERATION_INTEGRITY_ERROR", "生成结果未通过完整性校验，请联系管理员。")
    digest = sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != job.data_sha256:
        raise WebError(503, "GENERATION_INTEGRITY_ERROR", "生成结果未通过完整性校验，请联系管理员。")
    return FileResponse(
        path, media_type="application/zip", filename=f"data-{run_id}.zip",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "ETag": f'"{job.data_sha256}"',
            "X-Content-SHA256": job.data_sha256,
        },
    )
