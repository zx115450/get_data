"""Tool façades over existing Web services (no new business rules)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import ToolError


@dataclass(frozen=True)
class ToolContext:
    """Scoped execution context. Model args never carry owner/conversation ids."""

    db: Session
    owner_id: UUID
    conversation_id: UUID
    revision: Any
    question: str
    note: str | None = None
    # Set only after the user confirms a soft/hard tool suggestion.
    confirmed: bool = False
    config_revision: int | None = None
    source_ask_seq: int | None = None
    run_id: UUID | None = None
    plan_revision: int | None = None


def list_conversation_packs(ctx: ToolContext, args: dict) -> list[dict]:
    """Compact succeeded data.zip rows for Ask (same projection as former _ask_pack_catalog)."""
    del args
    from ..generation import conversation_packs

    return [
        {
            "version": pack.version,
            "plan_revision": pack.plan_revision,
            "created_at": pack.created_at.isoformat(),
            "count": pack.count,
            "data_size_bytes": pack.data_size_bytes,
            "download_path": pack.download_path,
        }
        for pack in conversation_packs(
            ctx.db, conversation_id=ctx.conversation_id, owner_id=ctx.owner_id
        )
    ]


def get_stage_status(ctx: ToolContext, args: dict) -> dict:
    """Stage index for the pinned revision (same as stage_dossier.load_stage)."""
    del args
    from ..stage_dossier import load_stage

    return load_stage(
        ctx.db,
        owner_id=ctx.owner_id,
        conversation_id=ctx.conversation_id,
        revision=ctx.revision,
        question=ctx.question,
        note=ctx.note,
    )


def explain_generation_failure(ctx: ToolContext, args: dict) -> dict:
    """Latest failed generation job summary for this conversation (no secrets / full sources)."""
    del args
    from ..generation_records import GenerationJob
    from ..models import Run

    job = ctx.db.scalar(
        select(GenerationJob)
        .join(Run, Run.id == GenerationJob.run_id)
        .where(
            Run.conversation_id == ctx.conversation_id,
            GenerationJob.owner_id == ctx.owner_id,
            GenerationJob.status == "failed",
        )
        .order_by(GenerationJob.created_at.desc(), GenerationJob.id.desc())
        .limit(1)
    )
    if job is None:
        return {"found": False, "summary": "本会话没有失败的生成任务记录。"}
    report = job.report if isinstance(job.report, dict) else {}
    detail = str(report.get("detail") or report.get("failure") or job.error_message or "")[:4000]
    analysis = str(report.get("analysis") or "")[:2000] or None
    return {
        "found": True,
        "job_id": str(job.id),
        "run_id": str(job.run_id),
        "plan_revision": job.plan_revision,
        "entry": report.get("entry"),
        "error_code": job.error_code,
        "error_message": (job.error_message or "")[:512] or None,
        "detail_excerpt": detail or None,
        "analysis": analysis,
    }


def patch_materials(ctx: ToolContext, args: dict) -> dict:
    """Merge field replacements onto the pinned revision and insert a new revision."""
    _require_confirm(ctx, "patch_materials")
    from ..http import version_conflict
    from ..models import Problem
    from ..schemas import Materials
    from ..workspace import _insert_revision, owned

    from ..http import WebError

    fields = args["fields"]
    try:
        problem = owned(ctx.db, Problem, ctx.revision.problem_id, ctx.owner_id, lock=True)
        if problem.current_revision != ctx.revision.number or problem.current_revision == 2_147_483_647:
            raise version_conflict()
        materials = dict(ctx.revision.materials)
        materials.update(fields)
        try:
            validated = Materials.model_validate(materials)
        except Exception as err:
            raise ToolError("INVALID_ARGS", "资料字段未通过校验。") from err
        problem.current_revision += 1
        revision = _insert_revision(ctx.db, problem, validated)
    except WebError as err:
        raise ToolError(err.code, err.message) from err
    return {"revision": revision.number, "fields": sorted(fields.keys())}


def enqueue_plan(ctx: ToolContext, args: dict) -> dict:
    """Create a planning run after hard confirm (same core as POST …/planning-runs)."""
    _require_confirm(ctx, "enqueue_plan")
    if ctx.config_revision is None:
        raise ToolError("INVALID_ARGS", "enqueue_plan 需要 config_revision。")
    from ..http import WebError
    from ..runs import _create
    from ..schemas import NewPlanningRun
    from ..workflow import planning

    body = NewPlanningRun(
        input_revision=ctx.revision.number,
        config_revision=ctx.config_revision,
        scope_version=planning.EXECUTOR_VERSION,
        goal=args["goal"],
        acknowledge_external_model=True,
        source_ask_seq=ctx.source_ask_seq,
    )
    try:
        snap = _create(ctx.db, ctx.conversation_id, ctx.owner_id, body)
    except WebError as err:
        raise ToolError(err.code, err.message) from err
    return {"run_id": str(snap.id), "status": snap.status, "goal": body.goal}


def enqueue_generation_stage(ctx: ToolContext, args: dict) -> dict:
    """Enqueue generator/validator/pack after hard confirm (same checks as generation route)."""
    _require_confirm(ctx, "enqueue_generation_stage")
    if ctx.run_id is None or ctx.plan_revision is None:
        raise ToolError("INVALID_ARGS", "enqueue_generation_stage 需要 run_id 与 plan_revision。")
    from hashlib import sha256

    from ..auto_programs import can_auto_fill, placeholder_programs
    from ..generation import (
        _approved_plan, _optional_programs, _status, ensure_materials, ensure_programs,
    )
    from ..generation_records import GenerationJob
    from ..http import WebError, version_conflict
    from ..models import Run
    from ..stage_dossier import continuation_block

    entry = args["entry"]
    try:
        run, _ = _approved_plan(ctx.db, ctx.run_id, ctx.owner_id)
    except WebError as err:
        raise ToolError(err.code, err.message) from err
    if ctx.plan_revision != run.plan_revision:
        raise version_conflict()
    materials = ensure_materials(ctx.db, run)
    suffix, generator_source, validator_source = _optional_programs(ctx.db, run, materials)
    blocked = continuation_block(
        entry,
        language=materials["language"],
        standard=str(materials.get("standard_source") or ""),
        generator=generator_source,
        validator=validator_source,
        auto_fill=can_auto_fill(ctx.db, ctx.owner_id),
    )
    if blocked:
        raise ToolError("MATERIALS_INCOMPLETE", blocked)
    if entry == "generator":
        suffix, generator_source, validator_source = placeholder_programs(materials["language"])
    elif entry == "validator":
        suffix, _, placeholder = placeholder_programs(materials["language"])
        validator_source = placeholder
    else:
        suffix, generator_source, validator_source = ensure_programs({
            "language": materials["language"],
            "generator_source": generator_source,
            "validator_source": validator_source,
        })
    generator_digest = sha256(generator_source.encode("utf-8")).hexdigest()
    validator_digest = sha256(validator_source.encode("utf-8")).hexdigest()
    ctx.db.execute(select(Run.id).where(Run.id == run.id).with_for_update(key_share=True)).one()
    active = ctx.db.scalar(select(GenerationJob).where(
        GenerationJob.run_id == run.id, GenerationJob.plan_revision == ctx.plan_revision,
        GenerationJob.status.in_(("queued", "running")),
    ))
    if active is not None:
        status = _status(active)
        return {"job_id": str(status.id), "status": status.status, "entry": entry, "reused": True}
    job = GenerationJob(
        run_id=run.id, owner_id=ctx.owner_id, plan_revision=ctx.plan_revision,
        request_id=ctx.db.info.get("request_id"),
        generator_suffix=suffix, validator_suffix=suffix,
        generator_source=generator_source, validator_source=validator_source,
        generator_sha256=generator_digest, validator_sha256=validator_digest,
        report={"entry": entry},
    )
    ctx.db.add(job)
    ctx.db.flush()
    status = _status(job)
    return {"job_id": str(status.id), "status": status.status, "entry": entry, "reused": False}


def export_statement_markdown(ctx: ToolContext, args: dict) -> dict:
    """Build download metadata for the pinned revision's OJ Markdown export."""
    del args
    from ..models import Problem
    from ..statement_markdown import build_problem_markdown, export_meta
    from ..workspace import owned

    problem = owned(ctx.db, Problem, ctx.revision.problem_id, ctx.owner_id)
    markdown = build_problem_markdown(title=problem.title, materials=ctx.revision.materials)
    meta = export_meta(title=problem.title, problem_id=problem.id, revision=ctx.revision.number)
    return {
        **meta,
        "bytes": len(markdown.encode("utf-8")),
        "preview_heading": f"# {problem.title}",
    }


def _require_confirm(ctx: ToolContext, name: str) -> None:
    if not ctx.confirmed:
        raise ToolError("CONFIRM_REQUIRED", f"{name} 需要用户确认后才能执行。")


HANDLERS: dict[str, Callable[[ToolContext, dict], Any]] = {
    "list_conversation_packs": list_conversation_packs,
    "get_stage_status": get_stage_status,
    "explain_generation_failure": explain_generation_failure,
    "export_statement_markdown": export_statement_markdown,
    "patch_materials": patch_materials,
    "enqueue_plan": enqueue_plan,
    "enqueue_generation_stage": enqueue_generation_stage,
}
