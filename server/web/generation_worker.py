"""Claim queued generation jobs and run approved plans inside the local sandbox.

Roles:
  poll     — Postgres SKIP LOCKED (compat / GET_DATA_WEB_TASK_DISPATCH=poll)
  publish  — Outbox relay to RabbitMQ get_data.generation.v1
  consume  — AMQP wake-up then the same sandbox path as poll
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import shutil
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError

from pipeline.kit_execution import generate_local

from .auto_programs import (
    explain_generation_failure, is_auto_fill_pending, persist_programs, synthesize_checker,
    synthesize_generator, synthesize_programs, synthesize_validator, tune_program,
)
from .config import DatabaseSettings
from .database import connect
from .generation import MAX_DATA_BYTES, data_path, ensure_materials
from .generation_records import GenerationJob
from .http import WebError
from .models import Run, User
from .program_repair import ensure_testlib_registration, ensure_validator_token_separators
from . import task_dispatch
from .workflow import service

JOB_LIFETIME = timedelta(minutes=30)
RETRY_DELAYS = (10, 60)
QUEUE = "get_data.generation.v1"
DEAD_QUEUE = QUEUE + ".dead"
log = logging.getLogger(__name__)


class Delivery(BaseModel, extra="forbid"):
    kind: Literal["generation"] = "generation"
    job_id: UUID
    attempt: int = Field(ge=1, strict=True)


def _expire_stale(db) -> None:
    db.execute(update(GenerationJob).where(
        GenerationJob.status == "running",
        GenerationJob.started_at.is_not(None),
        GenerationJob.started_at <= func.now() - JOB_LIFETIME,
    ).values(
        status="failed",
        error_code="GENERATION_INTERRUPTED",
        error_message="生成任务超时未完成。",
        finished_at=func.clock_timestamp(),
    ))


def _interrupt_orphans(sessions) -> int:
    """Fail in-flight jobs left by a previous worker process so the UI can retry."""
    with sessions.begin() as db:
        result = db.execute(update(GenerationJob).where(
            GenerationJob.status == "running",
        ).values(
            status="failed",
            error_code="GENERATION_INTERRUPTED",
            error_message="生成进程已重启，请重新点「写生成器 / 写校验器 / 打包」。",
            finished_at=func.clock_timestamp(),
        ))
        return int(result.rowcount or 0)


def _claim(sessions) -> UUID | None:
    with sessions.begin() as db:
        _expire_stale(db)
        job = db.scalar(select(GenerationJob).where(
            GenerationJob.status == "queued",
            GenerationJob.available_at <= func.now(),
        ).order_by(GenerationJob.available_at, GenerationJob.id).limit(1).with_for_update(skip_locked=True))
        if job is None:
            return None
        job.status = "running"
        job.started_at = db.scalar(select(func.clock_timestamp()))
        job.error_code = None
        job.error_message = None
        return job.id


def _truncate(message: str, limit: int = 480) -> str:
    text = " ".join(message.strip().split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _remember_detail(job: GenerationJob, message: str, *, analysis: dict | None = None) -> None:
    """Keep the multiline failure (and optional AI advice) beside the short summary."""
    from sqlalchemy.orm.attributes import flag_modified

    detail = (message or "").strip()
    if not detail and not analysis:
        return
    current = dict(job.report) if isinstance(job.report, dict) else {}
    if detail:
        current["detail"] = detail[:12_000]
        current["failure"] = detail[:12_000]
    if analysis:
        current["analysis"] = analysis
    job.report = current
    flag_modified(job, "report")


def _load(sessions, job_id: UUID) -> dict | None:
    with sessions.begin() as db:
        job = db.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != "running":
            return None
        enabled = db.scalar(select(User.enabled).where(User.id == job.owner_id).with_for_update(read=True))
        if not enabled:
            _mark_failed(job, "OWNER_DISABLED", "生成账号已停用。")
            return None
        run = db.get(Run, job.run_id, with_for_update=True)
        if run is None or run.owner_id != job.owner_id or run.status != "PLAN_READY":
            _mark_failed(job, "PLAN_NOT_READY", "批准方案已失效，请重新规划。")
            return None
        if run.plan_revision != job.plan_revision:
            _mark_failed(job, "VERSION_CONFLICT", "方案版本已变化，请刷新后重试。")
            return None
        try:
            plan, _ = service.checked_plan(db, run)
            materials = ensure_materials(db, run)
        except WebError as error:
            _mark_failed(job, error.code, error.message)
            return None
        assert plan.machine_range is not None
        context = {
            "attempt": job.attempt,
            "owner_id": job.owner_id,
            "run_id": job.run_id,
            "problem_id": run.problem_id,
            "plan_revision": job.plan_revision,
            "input_revision": run.input_revision,
            "request_id": job.request_id,
            "language": materials["language"],
            "materials": materials,
            "standard_source": materials["standard_source"],
            "machine_range": plan.machine_range.model_dump(mode="json", exclude_none=True),
            "allocations": [item.model_dump() for item in plan.allocations],
            "generator_suffix": job.generator_suffix,
            "validator_suffix": job.validator_suffix,
            "generator_source": job.generator_source,
            "validator_source": job.validator_source,
            "auto_fill": is_auto_fill_pending(job.generator_source) or is_auto_fill_pending(job.validator_source),
            "tune": None,
            "failure": "",
            "spj": getattr(plan, "judge", "standard") == "spj" or any(
                "特殊判题" in str(item) for item in (plan.machine_range.special_constraints or [])),
            "checker_source": "",
        }
        report = job.report if isinstance(job.report, dict) else None
        if report and report.get("checker_source"):
            context["checker_source"] = str(report["checker_source"])
        target = report.get("tune") if report else None
        if target in {"generator", "validator", "checker"}:
            context["tune"] = target
            context["failure"] = str(report.get("failure") or "")[:8_000]
            job.report = {"checker_source": context["checker_source"]} if context["checker_source"] else None
        elif report and report.get("entry") in {"generator", "validator", "pack"}:
            context["entry"] = report["entry"]
        return context


def _mark_failed(job: GenerationJob, code: str, message: str) -> None:
    job.status = "failed"
    job.error_code = code
    job.error_message = _truncate(message)
    _remember_detail(job, message)
    job.finished_at = func.clock_timestamp()


def _fail(sessions, job_id: UUID, attempt: int, code: str, message: str, *, retry: bool,
          analysis: dict | None = None) -> None:
    with sessions.begin() as db:
        job = db.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != "running" or job.attempt != attempt:
            return
        job.error_code = code
        job.error_message = _truncate(message)
        _remember_detail(job, message, analysis=analysis)
        if retry and job.attempt <= len(RETRY_DELAYS):
            delay = RETRY_DELAYS[job.attempt - 1]
            job.available_at = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=delay)
            job.attempt += 1
            job.published_at = None
            job.status = "queued"
            job.started_at = None
            return
        job.status = "failed"
        job.finished_at = func.clock_timestamp()


def _analyze_failure(sessions, settings, job_id: UUID, attempt: int, context: dict, message: str,
                     on_phase, on_think=None) -> dict | None:
    """Best-effort LLM pass so the workbench can show how to fix gen/validator."""
    if not needs_user_tune(message) and "编译" not in message and "退出码" not in message:
        # Still explain generic generation failures that mention programs.
        folded = message.casefold()
        if not any(token in folded for token in ("generator", "validator", "生成器", "校验器", "checker", "特殊判题")):
            return None
    try:
        return explain_generation_failure(
            sessions=sessions, settings=settings, owner_id=context["owner_id"],
            language=context["language"], failure=message,
            generator=context.get("generator_source") or "",
            validator=context.get("validator_source") or "",
            materials=context.get("materials") or {},
            task_id=job_id, on_phase=on_phase, on_think=on_think,
        )
    except Exception:
        log.exception("Failed to explain generation error for job %s", job_id)
        return None


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
            if size > MAX_DATA_BYTES:
                raise WebError(413, "GENERATION_TOO_LARGE", "生成数据包超过 512 MiB 限制。")
    return digest.hexdigest(), size


def _note_progress(sessions, job_id: UUID, attempt: int, *, phase: str | None = None,
                   draft: str | None = None, draft_chars: int | None = None,
                   thinking: str | None = None) -> None:
    from sqlalchemy.orm.attributes import flag_modified

    with sessions.begin() as db:
        job = db.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != "running" or job.attempt != attempt:
            return
        current = dict(job.report) if isinstance(job.report, dict) else {}
        if phase is not None:
            current["phase"] = phase
            if draft is None and thinking is None:
                current.pop("draft", None)
                current.pop("draft_chars", None)
                current.pop("thinking", None)
        if draft is not None:
            current["draft"] = draft[:12_000]
            current["draft_chars"] = draft_chars if draft_chars is not None else len(draft)
        if thinking is not None:
            current["thinking"] = thinking[:8_000]
        job.report = current
        flag_modified(job, "report")


def _progress_hooks(sessions, job_id: UUID, attempt: int):
    """Publish phase labels, thinking, and throttled source drafts for the workbench poller."""
    last = {"t": 0.0, "n": 0}
    think = {"t": 0.0, "n": 0}

    def on_phase(phase: str) -> None:
        last["t"], last["n"] = 0.0, 0
        think["t"], think["n"] = 0.0, 0
        _note_progress(sessions, job_id, attempt, phase=phase)

    def on_draft(side: str, text: str) -> None:
        now = time.monotonic()
        if now - last["t"] < 0.45 and len(text) - last["n"] < 700:
            return
        last["t"], last["n"] = now, len(text)
        preview = text if len(text) <= 12_000 else text[:6_000] + "\n…\n" + text[-5_500:]
        _note_progress(sessions, job_id, attempt, phase=side, draft=preview, draft_chars=len(text))

    def on_think(text: str) -> None:
        now = time.monotonic()
        if now - think["t"] < 0.35 and len(text) - think["n"] < 400:
            return
        think["t"], think["n"] = now, len(text)
        preview = text if len(text) <= 8_000 else text[:4_000] + "\n…\n" + text[-3_500:]
        _note_progress(sessions, job_id, attempt, thinking=preview)

    return on_phase, on_draft, on_think


def _persist_sources(sessions, job_id: UUID, context: dict, generator_source: str, validator_source: str) -> None:
    with sessions.begin() as db:
        job = db.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != "running" or job.attempt != context["attempt"]:
            raise WebError(409, "VERSION_CONFLICT", "生成任务状态已变化。")
        job.generator_source = generator_source
        job.validator_source = validator_source
        job.generator_sha256 = hashlib.sha256(generator_source.encode("utf-8")).hexdigest()
        job.validator_sha256 = hashlib.sha256(validator_source.encode("utf-8")).hexdigest()
        run = db.get(Run, context["run_id"], with_for_update=True)
        if run is None:
            raise WebError(404, "NOT_FOUND", "运行不存在。")
        persist_programs(db, run, context["language"], generator_source, validator_source)
    context["generator_source"] = generator_source
    context["validator_source"] = validator_source
    context["auto_fill"] = is_auto_fill_pending(generator_source) or is_auto_fill_pending(validator_source)


def _finish_stage(sessions, job_id: UUID, attempt: int, stage: str, preview: str) -> None:
    """Complete a generator/validator-only job without packing data.zip."""
    with sessions.begin() as db:
        job = db.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != "running" or job.attempt != attempt:
            return
        report = dict(job.report) if isinstance(job.report, dict) else {}
        report["entry"] = stage
        report["phase"] = "done"
        report["draft"] = preview[:12_000]
        report["draft_chars"] = len(preview)
        job.report = report
        job.status = "succeeded"
        job.error_code = None
        job.error_message = None
        job.finished_at = func.clock_timestamp()


def _apply_generator_only(sessions, settings, job_id: UUID, context: dict, on_phase, on_draft=None,
                          on_think=None) -> None:
    generator_source = synthesize_generator(
        sessions=sessions, settings=settings, owner_id=context["owner_id"],
        language=context["language"], materials=context["materials"],
        machine_range=context["machine_range"], task_id=job_id, on_phase=on_phase,
        on_draft=on_draft, on_think=on_think,
    )
    _persist_sources(sessions, job_id, context, generator_source, context["validator_source"])


def _apply_auto_fill(sessions, settings, job_id: UUID, context: dict, on_phase, on_draft=None,
                     on_think=None) -> None:
    generator_source, validator_source = synthesize_programs(
        sessions=sessions, settings=settings, owner_id=context["owner_id"],
        language=context["language"], materials=context["materials"],
        machine_range=context["machine_range"], task_id=job_id, on_phase=on_phase,
        on_draft=on_draft, on_think=on_think,
    )
    _persist_sources(sessions, job_id, context, generator_source, validator_source)


def needs_user_tune(message: str) -> bool:
    """Sandbox failures of the generator or validator wait for an explicit tweak."""
    text = message or ""
    folded = text.casefold()
    if any(token in text for token in ("无法启用", "无法启动", "无法应用", "需要 g++")):
        return False
    mentions_gen = "生成器" in text or "generator" in folded
    mentions_val = "校验器" in text or "validator" in folded or "特殊判题" in text or "checker" in folded
    if "标程" in text and not mentions_gen and not mentions_val:
        return False
    return mentions_gen or mentions_val


def _apply_validator_only(sessions, settings, job_id: UUID, context: dict, on_phase, on_draft=None,
                          on_think=None) -> None:
    if is_auto_fill_pending(context["generator_source"]):
        raise WebError(409, "MATERIALS_INCOMPLETE", "请先写好生成器，再写校验器。")
    validator_source = synthesize_validator(
        sessions=sessions, settings=settings, owner_id=context["owner_id"],
        language=context["language"], materials=context["materials"],
        machine_range=context["machine_range"], generator=context["generator_source"],
        task_id=job_id, on_phase=on_phase, on_draft=on_draft, on_think=on_think,
    )
    _persist_sources(sessions, job_id, context, context["generator_source"], validator_source)


def _ensure_checker(sessions, settings, job_id: UUID, context: dict, on_phase, work_root: Path,
                    on_draft=None, on_think=None) -> Path:
    source = context.get("checker_source") or ""
    if not source.strip():
        source = synthesize_checker(
            sessions=sessions, settings=settings, owner_id=context["owner_id"],
            language=context["language"], materials=context["materials"],
            machine_range=context["machine_range"], task_id=job_id, on_phase=on_phase,
            on_draft=on_draft, on_think=on_think, failure=context.get("failure") or "",
        )
        context["checker_source"] = source
        with sessions.begin() as db:
            job = db.get(GenerationJob, job_id, with_for_update=True)
            if job is None or job.status != "running" or job.attempt != context["attempt"]:
                raise WebError(409, "VERSION_CONFLICT", "生成任务状态已变化。")
            current = dict(job.report) if isinstance(job.report, dict) else {}
            current["checker_source"] = source
            job.report = current
    suffix = ".cpp" if context["language"] == "cpp" else ".py"
    path = work_root / f"checker{suffix}"
    path.write_text(source, encoding="utf-8")
    return path


def _apply_checker_tune(sessions, settings, job_id: UUID, context: dict, on_phase, on_draft=None,
                        on_think=None) -> None:
    source = synthesize_checker(
        sessions=sessions, settings=settings, owner_id=context["owner_id"],
        language=context["language"], materials=context["materials"],
        machine_range=context["machine_range"], task_id=job_id, on_phase=on_phase,
        on_draft=on_draft, on_think=on_think, failure=context.get("failure") or "",
    )
    # The failure log is already in the user message of synthesize via... we need to pass it.
    context["checker_source"] = source
    with sessions.begin() as db:
        job = db.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != "running" or job.attempt != context["attempt"]:
            raise WebError(409, "VERSION_CONFLICT", "生成任务状态已变化。")
        current = dict(job.report) if isinstance(job.report, dict) else {}
        current["checker_source"] = source
        job.report = current


def _apply_tune(sessions, settings, job_id: UUID, context: dict, on_phase, on_draft=None,
                on_think=None) -> None:
    try:
        generator_source, validator_source = tune_program(
            sessions=sessions, settings=settings, owner_id=context["owner_id"],
            language=context["language"], materials=context["materials"],
            machine_range=context["machine_range"], target=context["tune"],
            failure=context["failure"], generator=context["generator_source"],
            validator=context["validator_source"], task_id=job_id, on_phase=on_phase,
            on_draft=on_draft, on_think=on_think,
        )
    except WebError as error:
        detail = f"微调未完成：{error.message}"
        if context.get("failure"):
            detail = f"{detail} 原错误：{context['failure']}"
        raise WebError(error.status, "PROGRAM_NEEDS_TUNE", detail, retryable=False) from error
    with sessions.begin() as db:
        job = db.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != "running" or job.attempt != context["attempt"]:
            raise WebError(409, "VERSION_CONFLICT", "生成任务状态已变化。")
        job.generator_source = generator_source
        job.validator_source = validator_source
        job.generator_sha256 = hashlib.sha256(generator_source.encode("utf-8")).hexdigest()
        job.validator_sha256 = hashlib.sha256(validator_source.encode("utf-8")).hexdigest()
        run = db.get(Run, context["run_id"], with_for_update=True)
        if run is None:
            raise WebError(404, "NOT_FOUND", "运行不存在。")
        persist_programs(db, run, context["language"], generator_source, validator_source)
    context["generator_source"] = generator_source
    context["validator_source"] = validator_source


def _run_job(sessions, settings, job_id: UUID) -> None:
    context = _load(sessions, job_id)
    if context is None:
        return
    attempt = context["attempt"]
    work_root = Path(tempfile.mkdtemp(prefix="get-data-gen-"))
    target: Path | None = None
    note = think = None
    try:
        note, draft, think = _progress_hooks(sessions, job_id, attempt)
        entry = context.get("entry")
        if entry == "generator":
            _apply_generator_only(sessions, settings, job_id, context, note, draft, think)
            _finish_stage(sessions, job_id, attempt, "generator", context["generator_source"])
            return
        if entry == "validator":
            _apply_validator_only(sessions, settings, job_id, context, note, draft, think)
            _finish_stage(sessions, job_id, attempt, "validator", context["validator_source"])
            return
        if entry == "pack":
            if context["auto_fill"]:
                raise WebError(409, "MATERIALS_INCOMPLETE", "打包前需要已写好的生成器和校验器。")
        elif context["auto_fill"]:
            _apply_auto_fill(sessions, settings, job_id, context, note, draft, think)
        if context.get("tune") == "checker":
            _apply_checker_tune(sessions, settings, job_id, context, note, draft, think)
        elif context.get("tune"):
            _apply_tune(sessions, settings, job_id, context, note, draft, think)
        checker_path = None
        if context.get("spj"):
            checker_path = _ensure_checker(
                sessions, settings, job_id, context, note, work_root, draft, think)
        note("pack")
        work = work_root / "work"
        work.mkdir()
        generator = work_root / f"generator{context['generator_suffix']}"
        validator = work_root / f"validator{context['validator_suffix']}"
        generator_source = context["generator_source"]
        validator_source = context["validator_source"]
        if context["generator_suffix"] == ".cpp":
            generator_source = ensure_testlib_registration(generator_source, "generator")
        if context["validator_suffix"] == ".cpp":
            validator_source = ensure_testlib_registration(validator_source, "validator")
            validator_source = ensure_validator_token_separators(validator_source)
        generator.write_text(generator_source, encoding="utf-8")
        validator.write_text(validator_source, encoding="utf-8")
        stats = generate_local(
            standard_source=context["standard_source"],
            language=context["language"],
            machine_range=context["machine_range"],
            allocations=context["allocations"],
            generator=generator,
            validator=validator,
            work_dir=work,
            checker=checker_path,
        )
        produced = work / "data.zip"
        if not produced.is_file():
            raise RuntimeError("生成器未写出 data.zip")
        data_digest, size = _hash_file(produced)
        target = data_path(settings, context["owner_id"], job_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.with_suffix(".part")
        shutil.copyfile(produced, staging)
        staging.replace(target)
        report = {
            "format": "get-data.server-report.v1",
            "run_id": str(context["run_id"]),
            "input_revision": context["input_revision"],
            "plan_revision": context["plan_revision"],
            "request_id": context["request_id"],
            "verification": "逐组输入通过校验器。特殊判题只核对答案是否正确，不核对空格和换行。" if context.get("spj")
            else "逐组输入通过所提供的校验器，答案由题目资料中的标程生成。",
            **({"entry": context["entry"]} if context.get("entry") else {}),
            **({"checker_source": context["checker_source"]} if context.get("checker_source") else {}),
            **stats,
            "data_sha256": data_digest,
            "data_bytes": size,
            "phase": "done",
        }
    except WebError as error:
        if target is not None:
            target.unlink(missing_ok=True)
        analysis = None
        if error.code in {"PROGRAM_NEEDS_TUNE", "GENERATION_FAILED"} and note is not None:
            analysis = _analyze_failure(
                sessions, settings, job_id, attempt, context, error.message, note, think)
        _fail(sessions, job_id, attempt, error.code, error.message, retry=error.retryable,
              analysis=analysis)
        return
    except ValueError as error:
        if target is not None:
            target.unlink(missing_ok=True)
        message = str(error)
        analysis = (_analyze_failure(sessions, settings, job_id, attempt, context, message, note, think)
                    if note is not None else None)
        _fail(sessions, job_id, attempt, "GENERATION_FAILED", message, retry=False, analysis=analysis)
        return
    except RuntimeError as error:
        if target is not None:
            target.unlink(missing_ok=True)
        message = str(error)
        code = "PROGRAM_NEEDS_TUNE" if needs_user_tune(message) else "GENERATION_FAILED"
        analysis = (_analyze_failure(sessions, settings, job_id, attempt, context, message, note, think)
                    if note is not None else None)
        _fail(sessions, job_id, attempt, code, message, retry=False, analysis=analysis)
        return
    except Exception as error:
        if target is not None:
            target.unlink(missing_ok=True)
        log.exception("Generation job %s failed (%s)", job_id, type(error).__name__)
        detail = f"生成过程异常（{type(error).__name__}）：{error}"
        analysis = (_analyze_failure(sessions, settings, job_id, attempt, context, detail, note, think)
                    if note is not None else None)
        _fail(sessions, job_id, attempt, "GENERATION_PROCESSING_ERROR", detail, retry=True,
              analysis=analysis)
        return
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    with sessions.begin() as db:
        job = db.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != "running" or job.attempt != attempt:
            if target is not None:
                target.unlink(missing_ok=True)
            return
        job.report = report
        job.data_sha256 = data_digest
        job.data_size_bytes = size
        job.status = "succeeded"
        job.error_code = None
        job.error_message = None
        job.finished_at = func.clock_timestamp()


def tick(sessions, settings) -> bool:
    job_id = _claim(sessions)
    if job_id is None:
        return False
    _execute(sessions, settings, job_id)
    return True


def _execute(sessions, settings, job_id: UUID) -> None:
    try:
        _run_job(sessions, settings, job_id)
    except Exception:
        log.exception("Generation job %s crashed", job_id)
        with sessions.begin() as db:
            job = db.get(GenerationJob, job_id, with_for_update=True)
            if job is not None and job.status == "running":
                job.status = "failed"
                job.error_code = "GENERATION_PROCESSING_ERROR"
                job.error_message = "生成过程异常中断，请重试。"
                job.finished_at = func.clock_timestamp()


def publish_one(sessions, channel) -> bool:
    # Job row is the outbox. Uncertain broker confirms roll back published_at.
    with sessions.begin() as db:
        job = db.scalar(select(GenerationJob).where(
            GenerationJob.status == "queued", GenerationJob.published_at.is_(None),
            GenerationJob.available_at <= func.now(),
        ).order_by(GenerationJob.available_at, GenerationJob.id).limit(1).with_for_update(skip_locked=True))
        if job is None:
            return False
        message = Delivery(job_id=job.id, attempt=job.attempt)
        task_dispatch.publish_message(
            channel,
            queue=QUEUE,
            body=message.model_dump_json().encode(),
            message_id=f"{job.id}:{job.attempt}",
            correlation_id=job.request_id or str(job.id),
        )
        job.published_at = func.clock_timestamp()
    return True


def process_delivery(sessions, settings, message: Delivery) -> bool:
    with sessions.begin() as db:
        _expire_stale(db)
        job = db.get(GenerationJob, message.job_id, with_for_update=True)
        if job is None:
            return False
        if message.attempt > job.attempt:
            return False
        if job.attempt != message.attempt or job.status == "succeeded":
            return True
        if job.status == "failed":
            return False
        if job.published_at is None:
            return True  # Rolled-back publish will be resent by the relay.
        if job.status == "queued":
            job.status = "running"
            job.started_at = db.scalar(select(func.clock_timestamp()))
            job.error_code = None
            job.error_message = None
        elif job.status != "running":
            return True

    _execute(sessions, settings, message.job_id)

    with sessions.begin() as db:
        job = db.get(GenerationJob, message.job_id, with_for_update=True)
        if job is None:
            return False
        if job.status == "failed" and job.attempt == message.attempt:
            return False
        return True


def consume(sessions, settings, connection, channel, once):
    task_dispatch.consume_loop(
        sessions, settings, connection, channel,
        queue=QUEUE,
        parse_delivery=Delivery.model_validate_json,
        process_delivery=process_delivery,
        once=once,
    )


def run_broker(sessions, settings, role, once):
    task_dispatch.run_broker(
        sessions, settings, role, once,
        queue=QUEUE,
        dead_queue=DEAD_QUEUE,
        publish_one=publish_one,
        parse_delivery=Delivery.model_validate_json,
        process_delivery=process_delivery,
    )


def run_poll(sessions, settings, once):
    while True:
        try:
            worked = tick(sessions, settings)
        except SQLAlchemyError:
            log.warning("Generation worker database unavailable")
            if once:
                raise SystemExit(1) from None
            time.sleep(3)
            continue
        if once:
            return
        if not worked:
            time.sleep(1)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "role", nargs="?", choices=("poll", "publish", "consume"), default=None,
        help="poll=库内领取；publish/consume=Outbox。省略时按 GET_DATA_WEB_TASK_DISPATCH 选择 poll 或 consume",
    )
    parser.add_argument("--once", action="store_true", help="最多处理一个任务后退出")
    args = parser.parse_args(argv)
    try:
        settings = DatabaseSettings()
    except ValidationError:
        raise SystemExit("数据库配置不符合要求。") from None
    role = args.role
    if role is None:
        role = "consume" if settings.task_dispatch == "outbox" else "poll"
    if role in {"publish", "consume"} and settings.rabbitmq_url is None:
        raise SystemExit("Set GET_DATA_WEB_RABBITMQ_URL for generation publish/consume.\n")
    engine, sessions = connect(settings)
    try:
        orphans = _interrupt_orphans(sessions)
        if orphans:
            log.warning("Interrupted %s orphaned generation job(s) after restart", orphans)
        if role == "poll":
            run_poll(sessions, settings, args.once)
            return
        task_dispatch.broker_main_loop(
            role=role,
            once=args.once,
            label="Generation",
            run_once=lambda: run_broker(sessions, settings, role, args.once),
        )
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
