"""Owner-only cross-process traces projected from committed workflow records."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import and_, select

from .http import Actor, Db, not_found
from .models import AskTurn, Decision, Message, PlanningCall, Run, RunAskSource, RunEvent, StageAttempt
from utils.run_trace import run_traceparent, span_id
from .workflow.state import ACTIVE, STAGES, TERMINAL

router = APIRouter(tags=["execution traces"])
Source = Literal["api", "worker", "model", "user", "workflow", "artifact"]
ERRORS = {
    "ASK_CONTEXT_CHANGED", "ASK_EMPTY_REPLY", "ASK_INCOMPLETE", "ASK_INTERRUPTED", "ASK_OUTPUT_LIMIT",
    "ASK_PROVIDER_FAILED", "CHECKPOINT_INVALID", "MODEL_CALL_ALREADY_RESERVED", "MODEL_CALL_NOT_SENT",
    "MODEL_CALL_UNCERTAIN", "MODEL_PLAN_EVIDENCE_INVALID", "MODEL_PLAN_INVALID", "MODEL_PLAN_STRUCTURE_INVALID",
    "MODEL_RESERVATION_MISSING", "PLANNING_INPUT_LIMIT", "PLANNING_NEEDS_DETAILS", "PLANNING_SCOPE_CHANGED",
    "PLANNING_STREAM_STOPPED", "STAGE_ATTEMPT_LIMIT", "STAGE_RESULT_INVALID",
}
ATTEMPT_STATES = {"RUNNING", "COMPLETED", "FAILED", "WAITING_USER", "CANCELLED", "INTERRUPTED", "PAUSED"}
DECISION_STATES = {"PENDING", "ANSWERED", "APPROVED", "REJECTED", "SUPERSEDED", "INVALIDATED"}


class TraceSpan(BaseModel):
    span_id: str
    parent_span_id: str | None
    name: str
    source: Source
    status: str
    started_at: datetime | None
    ended_at: datetime | None
    attributes: dict[str, str | int | bool]


class ExecutionTrace(BaseModel):
    trace_id: str
    kind: Literal["ask", "run"]
    request_id: str | None
    status: str
    spans: list[TraceSpan]


def _hex(value, length):
    return value if value and len(value) == length and re.fullmatch("[a-f0-9]+", value) else None


def _error(code):
    return code if code in ERRORS else ("OTHER" if code else None)


def _usage(row):
    return dict(input_tokens=row.input_tokens, output_tokens=row.output_tokens, total_tokens=row.total_tokens,
                prompt_revision=_hex(row.prompt_revision, 64))


def _span(task, key, parent, name, source, status, start, end=None, **metadata):
    return TraceSpan(span_id=span_id(task, key), parent_span_id=span_id(task, parent) if parent else None,
                     name=name, source=source, status=status, started_at=start, ended_at=end,
                     attributes={key: val for key, val in metadata.items() if val is not None})


def _ask(db, owner_id, conversation_id, condition):
    t = AskTurn
    row = db.execute(select(
        t.id, t.status, t.request_id, t.created_at, t.claimed_at, t.dispatched_at, t.finished_at,
        t.input_revision, t.config_revision, t.error_code, t.input_tokens, t.output_tokens, t.total_tokens,
        t.prompt_revision, Message.created_at.label("message_time"),
    ).outerjoin(Message, and_(Message.conversation_id == t.conversation_id, Message.seq == t.assistant_seq,
                             Message.role == "assistant")).where(
        t.conversation_id == conversation_id, t.owner_id == owner_id, condition)).one_or_none()
    if row is None:
        raise not_found()
    task, status, request_id = row.id, row.status, _hex(row.request_id, 32)
    end = row.finished_at or row.message_time
    spans = [
        _span(task, "root", None, "ask", "api" if request_id else "workflow", status, row.created_at, end, input_revision=row.input_revision,
              config_revision=row.config_revision, error_code=_error(row.error_code)),
    ]
    if request_id:
        spans.append(_span(task, "submit", "root", "api.submit", "api", "accepted", row.created_at, row.created_at,
                           request_id=request_id))
    if row.claimed_at or row.dispatched_at or status in {"running", "completed"}:
        spans.append(_span(task, "worker", "root", "ask.worker", "worker", status, row.claimed_at, end,
                           error_code=_error(row.error_code)))
    if row.dispatched_at:
        model_status = {"completed": "RETURNED", "running": "SENDING"}.get(status, "UNKNOWN")
        if row.error_code in {"ASK_PROVIDER_FAILED", "ASK_INCOMPLETE"}:
            model_status = "FAILED"
        # An interrupted local worker cannot establish when the remote provider stopped.
        settled = end if model_status in {"RETURNED", "FAILED"} else None
        # 0005 marked older, successful Ask rows as dispatched using their creation timestamp.
        dispatch = None if row.claimed_at is None and row.dispatched_at == row.created_at else row.dispatched_at
        spans.append(_span(task, "call", "worker", "model.call", "model", model_status, dispatch, settled,
                           config_revision=row.config_revision, **_usage(row)))
    return ExecutionTrace(trace_id=task.hex, kind="ask", request_id=request_id, status=status, spans=spans)


@router.get("/conversations/{conversation_id}/ask/{turn_id}/trace", response_model=ExecutionTrace)
def ask_trace(conversation_id: UUID, turn_id: UUID, actor: Actor, db: Db):
    return _ask(db, actor.id, conversation_id, AskTurn.id == turn_id)


@router.get("/conversations/{conversation_id}/messages/{seq}/trace", response_model=ExecutionTrace)
def message_trace(conversation_id: UUID, seq: int, actor: Actor, db: Db):
    if not 1 <= seq <= 2**63 - 1:
        raise not_found()
    return _ask(db, actor.id, conversation_id, AskTurn.assistant_seq == seq)


def _artifacts(db, task):
    from .artifact_records import RunArtifact as A

    rows = db.execute(select(A.id, A.kind, A.plan_revision, A.backend, A.sha256, A.size_bytes,
                             A.started_at, A.created_at, A.request_id)
                      .where(A.run_id == task).order_by(A.created_at, A.id))
    for row in rows:
        if row.kind in {"range.json", "generation-kit.zip"}:
            yield _span(task, f"artifact:{row.id}", "root", "artifact.archive", "artifact", "stored",
                        row.started_at, row.created_at, kind=row.kind, plan_revision=row.plan_revision,
                        backend=row.backend if row.backend in {"postgres", "minio"} else None,
                        sha256=_hex(row.sha256, 64), size_bytes=row.size_bytes, request_id=_hex(row.request_id, 32))


@router.get("/runs/{run_id}/trace", response_model=ExecutionTrace)
def run_trace(run_id: UUID, actor: Actor, db: Db):
    run = db.execute(select(Run.id, Run.status, Run.execution_mode, Run.input_revision, Run.config_revision,
                            Run.created_at, Run.error_code, AskTurn.id.label("source_ask"), AskTurn.assistant_seq).select_from(Run)
                     .outerjoin(RunAskSource, Run.id == RunAskSource.run_id)
                     .outerjoin(AskTurn, and_(AskTurn.id == RunAskSource.turn_id, AskTurn.owner_id == Run.owner_id,
                                              AskTurn.conversation_id == Run.conversation_id, AskTurn.input_revision == Run.input_revision,
                                              AskTurn.status == "completed"))
                     .where(Run.id == run_id, Run.owner_id == actor.id).with_for_update(read=True, of=Run)).one_or_none()
    if run is None:
        raise not_found()
    ev = RunEvent
    transitions = db.execute(select(
        ev.seq, ev.created_at, ev.kind, ev.request_id, ev.payload["status"].as_string().label("state"),
        ev.payload["stage"].as_string().label("stage"),
    ).where(ev.run_id == run_id, ev.kind.in_(("run.state_changed", "run.finished"))).order_by(ev.seq)).all()
    initial = next((e for e in transitions if e.seq == 1), None)
    request_id = _hex(initial.request_id, 32) if initial else None
    terminal = next((e.created_at for e in reversed(transitions) if e.kind == "run.finished"), None)
    spans = [
        _span(run_id, "root", None, "run", "api" if request_id else "workflow", run.status, run.created_at, terminal,
              execution_mode=run.execution_mode, input_revision=run.input_revision, config_revision=run.config_revision,
              error_code=_error(run.error_code), source_ask_seq=run.assistant_seq,
              source_ask_trace_id=run.source_ask.hex if run.source_ask else None),
    ]
    if request_id:
        spans.append(_span(run_id, "submit", "root", "api.submit", "api", "accepted", run.created_at, run.created_at,
                           request_id=request_id))
    for event in transitions:
        if event.seq != 1 and event.state in ACTIVE + TERMINAL:
            rid = _hex(event.request_id, 32)
            spans.append(_span(run_id, f"state:{event.seq}", "root", "run.transition", "api" if rid else "workflow",
                               event.state, event.created_at, event.created_at, request_id=rid,
                               stage=event.stage if event.stage in STAGES else None))
    attempt = StageAttempt
    attempts = db.execute(select(attempt.number, attempt.stage, attempt.status, attempt.created_at, attempt.ended_at,
                                 attempt.error_code).where(attempt.run_id == run_id).order_by(attempt.number)).all()
    by_number = {a.number: a for a in attempts}
    for a in attempts:
        spans.append(_span(run_id, f"attempt:{a.number}", "root", "stage.attempt", "worker",
                           a.status if a.status in ATTEMPT_STATES else "UNKNOWN", a.created_at, a.ended_at,
                           stage=a.stage if a.stage in STAGES else None, attempt=a.number, error_code=_error(a.error_code)))
    d = Decision
    resolutions = dict(db.execute(select(ev.payload["decision_id"].as_string(), ev.request_id).where(
        ev.run_id == run_id, ev.kind == "decision.resolved", ev.request_id.is_not(None))).all())
    for decision in db.execute(select(d.id, d.kind, d.stage, d.status, d.created_at, d.resolved_at)
                               .where(d.run_id == run_id).order_by(d.created_at, d.id)):
        if decision.kind in {"questions", "approval"}:
            spans.append(_span(run_id, f"decision:{decision.id}", "root", "user." + decision.kind, "user",
                               decision.status if decision.status in DECISION_STATES else "UNKNOWN",
                               decision.created_at, decision.resolved_at, stage=decision.stage if decision.stage in STAGES else None,
                               request_id=_hex(resolutions.get(str(decision.id)), 32)))
    call = PlanningCall
    c = db.execute(select(call.attempt_no, call.status, call.created_at, call.dispatched_at, call.input_tokens,
                          call.output_tokens, call.total_tokens, call.prompt_revision).where(call.run_id == run_id)).one_or_none()
    if c is not None:
        parent = f"attempt:{c.attempt_no}"
        a = by_number[c.attempt_no]
        sent = c.status in {"SENDING", "RETURNED", "UNKNOWN"}
        spans.append(_span(run_id, "reservation", parent, "model.reservation", "worker",
                           "DISPATCHED" if sent else c.status, c.created_at,
                           c.dispatched_at if sent else (a.ended_at if c.status == "NOT_SENT" else None),
                           attempt=c.attempt_no, config_revision=run.config_revision))
        if sent:
            spans.append(_span(run_id, "call", parent, "model.call", "model", c.status, c.dispatched_at,
                               a.ended_at if c.status == "RETURNED" else None,
                               attempt=c.attempt_no, config_revision=run.config_revision, **_usage(c)))
    spans.extend(_artifacts(db, run_id))
    # Keep the root first. Records with an unknown historical start have no fabricated timestamp.
    spans[1:] = sorted(spans[1:], key=lambda s: (s.started_at is None, s.started_at))
    return ExecutionTrace(trace_id=run_id.hex, kind="run", request_id=request_id, status=run.status, spans=spans)
