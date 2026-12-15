from __future__ import annotations

import json
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, computed_field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Checkpoint, Decision, PlanRevision, PlanningCall, Run, RunEvent, StageAttempt
from ..schemas import RunSnapshot
from .contracts import DecisionCard, DataPlan, StageOutput
from .planning_draft import PlanningDraft
from .preview import STAGE_NAMES
from .state import Stage


class DecisionInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    stage: Stage
    status: str
    input_revision: int
    plan_revision: int | None
    fingerprint: str
    card: DecisionCard
    response: dict | None
    created_at: datetime
    resolved_at: datetime | None


class PlanInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    number: int
    plan: DataPlan
    digest: str
    reason: str | None

    @computed_field
    @property
    def range_json_text(self) -> str | None:
        spec = self.plan.machine_range
        return json.dumps(spec.model_dump(mode="json", exclude_none=True), ensure_ascii=False, indent=2) if spec else None


class PlanningUsage(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    status: str
    input_tokens: int | None
    output_tokens: int | None
    feedback: list[str] | None


class AttemptInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    number: int
    stage: Stage
    status: str
    created_at: datetime
    ended_at: datetime | None
    error_code: str | None


class StepInfo(BaseModel):
    stage: str
    title: str
    status: str
    output: StageOutput | None = None


class WorkflowSnapshot(BaseModel):
    run: RunSnapshot
    steps: list[StepInfo]
    decisions: list[DecisionInfo]
    plans: list[PlanInfo]
    attempts: list[AttemptInfo]
    planning_usage: PlanningUsage | None = None
    planning_draft: PlanningDraft | None = None


class DecisionReceipt(BaseModel):
    run: RunSnapshot
    decision: DecisionInfo


def snapshot(db: Session, run: Run) -> WorkflowSnapshot:
    decisions = list(db.scalars(select(Decision).where(Decision.run_id == run.id)
                                .order_by(Decision.created_at, Decision.id)))
    checkpoints = {item.stage: item for item in db.scalars(select(Checkpoint).where(Checkpoint.run_id == run.id))}
    plans = db.scalars(select(PlanRevision).where(PlanRevision.run_id == run.id).order_by(PlanRevision.number)).all()
    attempts = db.scalars(select(StageAttempt).where(StageAttempt.run_id == run.id).order_by(StageAttempt.number)).all()
    steps = []
    for stage, title in STAGE_NAMES.items():
        pending = any(d.status == "PENDING" and d.stage == stage for d in decisions)
        checkpoint = checkpoints.get(stage)
        if run.execution_mode == "planning" and stage in ("S4", "S5", "S6"):
            status = "NOT_IN_SCOPE"
        elif stage == "S3":
            approvals = [d for d in decisions if d.stage == "S2" and d.kind == "approval"]
            if any(d.status == "APPROVED" for d in approvals):
                status = "APPROVED"
            elif any(d.status == "PENDING" for d in approvals):
                status = "PAUSED" if run.status == "PAUSED" else "WAITING_USER"
            elif run.stage == "S2" and approvals and run.status == "CANCELLED":
                status = "CANCELLED"
            else:
                status = "NOT_STARTED"
        elif stage == run.stage and run.status == "PAUSED" and pending and stage != "S2":
            status = "PAUSED"
        elif stage == run.stage and run.status == "WAITING_USER" and not checkpoint:
            status = "WAITING_USER"
        elif checkpoint is not None:
            status = "COMPLETED" if run.execution_mode == "planning" else "PREVIEW_DONE"
        elif stage == run.stage:
            status = "RECORD_ONLY" if run.execution_mode == "record_only" else run.status
        else:
            status = "NOT_STARTED"
        steps.append(StepInfo(stage=stage, title=title, status=status,
                              output=StageOutput.model_validate(checkpoint.output) if checkpoint else None))
    usage = db.get(PlanningCall, run.id) if run.execution_mode == "planning" else None
    draft = None
    if run.execution_mode == "planning" and run.stage == "S2" and run.status == "RUNNING":
        payload = db.scalar(select(RunEvent.payload).where(RunEvent.run_id == run.id, RunEvent.kind == "planning.draft",
                                                           RunEvent.payload["attempt_no"].as_integer() == run.attempt_no)
                            .order_by(RunEvent.seq.desc()).limit(1))
        if payload is not None:
            draft = PlanningDraft.model_validate(payload["planning_draft"])
    return WorkflowSnapshot(run=RunSnapshot.model_validate(run), steps=steps,
                            decisions=[DecisionInfo.model_validate(d) for d in decisions],
                            plans=[PlanInfo.model_validate(p) for p in plans],
                            attempts=[AttemptInfo.model_validate(a) for a in attempts],
                            planning_usage=PlanningUsage.model_validate(usage) if usage else None, planning_draft=draft)
