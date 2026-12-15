from __future__ import annotations

from collections.abc import Callable
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from .http import Actor, Db, IdempotencyKey, WebError, idempotent, not_found, version_conflict
from .models import AskTurn, Conversation, Decision, Message, ModelConfigRevision, Problem, Run, RunAskSource, RunEvent
from .schemas import AnalysisConfig, EventInfo, NewPlanningRun, NewPreviewRun, NewRun, PlanningConfig, RunCommand, RunSnapshot
from .workflow import planning, service, views
from .workflow.contracts import DecisionRequest
from .workflow.state import ACTIVE
from .workspace import Cursor, Limit, Offset, owned

router = APIRouter(tags=["runs"])


def _current_config(db: Session) -> ModelConfigRevision:
    config = db.scalar(select(ModelConfigRevision).where(ModelConfigRevision.owner_id.is_(None))
                       .order_by(ModelConfigRevision.id.desc()).limit(1))
    if config is None:
        raise WebError(503, "ANALYSIS_NOT_CONFIGURED", "尚未配置需求分析，请联系管理员。")
    return config


def _planning_config(db: Session, owner_id: UUID) -> ModelConfigRevision:
    personal = ModelConfigRevision.owner_id == owner_id
    platform = ModelConfigRevision.owner_id.is_(None) & (ModelConfigRevision.provider == "openai")
    config = db.scalar(select(ModelConfigRevision).where(or_(personal, platform))
                       .order_by(ModelConfigRevision.owner_id.is_not(None).desc(), ModelConfigRevision.id.desc())
                       .limit(1))
    try:
        policy = planning.Policy.from_revision(config, owner_id)
        if policy.max_output_tokens < 10_000:
            raise ValueError
    except ValueError:
        raise WebError(503, "PLANNING_NOT_CONFIGURED", "请先在模型设置中选择服务和模型，也可以使用流程演练。") from None
    return config


def _source_turn(db: Session, conversation: Conversation, body: NewPlanningRun) -> UUID | None:
    if body.source_ask_seq is None:
        return None
    row = db.execute(select(AskTurn.id, AskTurn.input_revision).join(Message, and_(
        Message.conversation_id == AskTurn.conversation_id, Message.seq == AskTurn.assistant_seq,
    )).where(AskTurn.conversation_id == conversation.id, AskTurn.owner_id == conversation.owner_id,
             AskTurn.problem_id == conversation.problem_id, AskTurn.assistant_seq == body.source_ask_seq,
             AskTurn.status == "completed", Message.role == "assistant")).one_or_none()
    if row is None:
        raise WebError(404, "ASK_SOURCE_NOT_FOUND", "未找到本会话中对应的已完成 Ask 回复。")
    if row.input_revision != body.input_revision:
        raise WebError(409, "ASK_SOURCE_REVISION_CHANGED", "这条 Ask 回复来自其他题面版本，请重新选取来源。")
    return row.id


def _create(db: Session, conversation_id: UUID, owner_id: UUID,
            body: NewRun | NewPreviewRun | NewPlanningRun) -> RunSnapshot:
    conversation = owned(db, Conversation, conversation_id, owner_id, lock=True)
    problem = owned(db, Problem, conversation.problem_id, owner_id, shared=True)
    if problem.current_revision != body.input_revision:
        raise version_conflict()
    scope = None
    source_id = None
    if isinstance(body, NewPlanningRun):
        if not body.acknowledge_external_model:
            raise WebError(422, "MODEL_CONSENT_REQUIRED", "请明确同意规划资料的发送范围。")
        config = _planning_config(db, owner_id)
        if config.id != body.config_revision or body.scope_version != planning.EXECUTOR_VERSION:
            raise version_conflict()
        source_id = _source_turn(db, conversation, body)
        mode, config_id, scope = "planning", config.id, body.scope_version
    elif isinstance(body, NewPreviewRun):
        if not body.acknowledge_preview:
            raise WebError(422, "PREVIEW_AUTHORIZATION_REQUIRED", "请明确同意仅启动流程演练。")
        mode, config_id = "preview", None
    else:
        if not body.acknowledge_analysis:
            raise WebError(422, "ANALYSIS_AUTHORIZATION_REQUIRED", "请明确授权当前版本的需求分析。")
        config = _current_config(db)
        if config.id != body.config_revision:
            raise version_conflict()
        mode, config_id = "record_only", config.id
    if db.scalar(select(Run.id).where(Run.conversation_id == conversation_id, Run.status.in_(ACTIVE))) is not None:
        raise WebError(409, "ACTIVE_RUN_EXISTS", "请先处理本会话的活动运行。")
    run = Run(owner_id=owner_id, conversation_id=conversation_id, problem_id=problem.id,
              input_revision=body.input_revision, config_revision=config_id, goal=body.goal,
              status="QUEUED", stage="S1", version=1, last_event_seq=0,
              execution_mode=mode, planning_scope=scope)
    db.add(run)
    db.flush()
    if source_id is not None:
        db.add(RunAskSource(run_id=run.id, turn_id=source_id))
    service.append_event(db, run, "run.state_changed")
    return RunSnapshot.model_validate(run)


@router.get("/analysis-config", response_model=AnalysisConfig)
def get_analysis_config(actor: Actor, db: Db):
    return _current_config(db)


@router.post("/conversations/{conversation_id}/runs", status_code=201, response_model=RunSnapshot)
def create_run(conversation_id: UUID, body: NewRun, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    return idempotent(db, actor, "create_run", key, request, body,
                      lambda: _create(db, conversation_id, actor.id, body))


@router.post("/conversations/{conversation_id}/preview-runs", status_code=201, response_model=RunSnapshot)
def create_preview(conversation_id: UUID, body: NewPreviewRun, actor: Actor, db: Db, request: Request,
                   key: IdempotencyKey):
    return idempotent(db, actor, "create_preview", key, request, body,
                      lambda: _create(db, conversation_id, actor.id, body))


@router.get("/planning-config", response_model=PlanningConfig)
def get_planning_config(actor: Actor, db: Db):
    config = _planning_config(db, actor.id)
    return PlanningConfig(id=config.id, provider=config.provider, model=config.model, max_calls=1,
                          max_output_tokens=config.max_output_tokens, destination=config.base_url or planning.DESTINATION,
                          data_scope=planning.DATA_SCOPE, scope_version=planning.EXECUTOR_VERSION)


@router.post("/conversations/{conversation_id}/planning-runs", status_code=201, response_model=RunSnapshot)
def create_planning(conversation_id: UUID, body: NewPlanningRun, actor: Actor, db: Db, request: Request,
                    key: IdempotencyKey):
    return idempotent(db, actor, "create_planning", key, request, body,
                      lambda: _create(db, conversation_id, actor.id, body))


@router.get("/conversations/{conversation_id}/runs", response_model=list[RunSnapshot])
def list_runs(conversation_id: UUID, actor: Actor, db: Db, limit: Limit = 30, offset: Offset = 0):
    owned(db, Conversation, conversation_id, actor.id)
    return db.scalars(select(Run).where(Run.conversation_id == conversation_id, Run.owner_id == actor.id)
                      .order_by(Run.created_at.desc(), Run.id.desc()).limit(limit).offset(offset)).all()


@router.get("/runs/{run_id}", response_model=RunSnapshot)
def get_run(run_id: UUID, actor: Actor, db: Db):
    return owned(db, Run, run_id, actor.id)


@router.get("/runs/{run_id}/workflow", response_model=views.WorkflowSnapshot)
def get_workflow(run_id: UUID, actor: Actor, db: Db):
    # Serialize a multi-query snapshot against changes to this run, within one short transaction.
    return views.snapshot(db, owned(db, Run, run_id, actor.id, shared=True))


@router.get("/runs/{run_id}/analysis-config", response_model=AnalysisConfig)
def get_run_config(run_id: UUID, actor: Actor, db: Db):
    run = owned(db, Run, run_id, actor.id)
    if run.config_revision is None:
        raise not_found()
    return db.get(ModelConfigRevision, run.config_revision)


@router.get("/runs/{run_id}/events", response_model=list[EventInfo])
def list_events(run_id: UUID, actor: Actor, db: Db, after: Cursor = 0, limit: Limit = 30):
    owned(db, Run, run_id, actor.id)
    return db.scalars(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.seq > after)
                      .order_by(RunEvent.seq).limit(limit)).all()


def _mutate(db: Session, run_id: UUID, owner_id: UUID, expected_version: int,
            mutation: Callable[[Run], BaseModel]) -> BaseModel:
    run = owned(db, Run, run_id, owner_id, lock=True)
    if run.version != expected_version:
        raise version_conflict()
    try:
        return mutation(run)
    except service.WorkflowError as error:
        raise WebError(error.http_status, error.code, str(error)) from None


def _control(run_id: UUID, body: RunCommand, actor: Actor, db: Db, request: Request, key: IdempotencyKey,
             command: Literal["pause", "resume", "cancel"]):
    def mutate(run: Run) -> RunSnapshot:
        service.command(db, run, command)
        return RunSnapshot.model_validate(run)

    return idempotent(db, actor, f"{command}_run", key, request, body,
                      lambda: _mutate(db, run_id, actor.id, body.expected_version, mutate))


@router.post("/runs/{run_id}/pause", status_code=202, response_model=RunSnapshot)
def pause_run(run_id: UUID, body: RunCommand, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    return _control(run_id, body, actor, db, request, key, "pause")


@router.post("/runs/{run_id}/resume", status_code=202, response_model=RunSnapshot)
def resume_run(run_id: UUID, body: RunCommand, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    return _control(run_id, body, actor, db, request, key, "resume")


@router.post("/runs/{run_id}/cancel", status_code=202, response_model=RunSnapshot)
def cancel_run(run_id: UUID, body: RunCommand, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    return _control(run_id, body, actor, db, request, key, "cancel")


@router.post("/runs/{run_id}/decisions/{decision_id}", response_model=views.DecisionReceipt)
def resolve_decision(run_id: UUID, decision_id: UUID, body: DecisionRequest, actor: Actor, db: Db,
                     request: Request, key: IdempotencyKey):
    def mutate(run: Run) -> views.DecisionReceipt:
        service.resolve(db, run, decision_id, body, actor.id)
        return views.DecisionReceipt(run=RunSnapshot.model_validate(run),
                                     decision=views.DecisionInfo.model_validate(db.get(Decision, decision_id)))

    return idempotent(db, actor, "resolve_decision", key, request, body,
                      lambda: _mutate(db, run_id, actor.id, body.expected_version, mutate))
