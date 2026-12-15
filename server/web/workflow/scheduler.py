from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from inspect import getattr_static
from typing import Callable, Literal
from uuid import UUID, uuid4

from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from ..models import Checkpoint, PlanningCall, Run, StageAttempt, User
from ..security import content_digest
from . import planning
from .contracts import QuestionSet, StageOutput
from .planning_draft import DraftProgress, PlanningDraft
from .preview import PreviewInput, approval_for, execute_preview
from .service import (
    WorkflowError, append_event, change_state, db_time, offer_decision, stage_inputs, state_of, store_plan,
)
from .state import CLAIMED, MAX_STAGE_ATTEMPTS, State

Work = PreviewInput | planning.PlanningInput
Result = StageOutput | QuestionSet | planning.PlanningResult


@dataclass(frozen=True)
class Lease:
    run_id: UUID
    owner_id: UUID
    number: int
    token: UUID
    work: Work
    dependency_digest: str


class StageScheduler:
    """Shared queue for preview and planning. Neither mode owns external execution processes."""

    mode: Literal["preview", "planning"]

    def __init__(self, sessions: sessionmaker[Session], *, lease_seconds: int):
        if not 1 <= lease_seconds <= 300:
            raise ValueError("stage lease must be between 1 and 300 seconds")
        self.sessions = sessions
        self.ttl = timedelta(seconds=lease_seconds)

    def claim(self) -> Lease | None:
        with self.sessions.begin() as db:
            candidates = db.execute(select(Run.id, Run.owner_id).join(User, Run.owner_id == User.id).where(
                Run.execution_mode == self.mode, Run.status == "QUEUED", User.enabled.is_(True),
            ).order_by(Run.created_at, Run.id).limit(16)).all()
            for run_id, owner_id in candidates:
                user = _lock_owner(db, owner_id)
                if user is None or not user.enabled:
                    continue
                run = db.scalar(select(Run).where(Run.id == run_id, Run.status == "QUEUED",
                                                 Run.execution_mode == self.mode).with_for_update(skip_locked=True))
                if run is None:
                    continue
                use_model = self.mode == "planning" and run.stage == "S2"
                if use_model and db.get(PlanningCall, run.id) is not None:
                    _fail(db, run, "MODEL_CALL_ALREADY_RESERVED")
                    continue
                count = db.scalar(select(func.count()).select_from(StageAttempt).where(
                    StageAttempt.run_id == run.id, StageAttempt.stage == run.stage,
                ))
                if count >= MAX_STAGE_ATTEMPTS:
                    _fail(db, run, "STAGE_ATTEMPT_LIMIT")
                    continue
                try:
                    work, digest = stage_inputs(db, run)
                except WorkflowError as e:
                    _fail(db, run, e.code)
                    continue
                token = uuid4()
                run.attempt_no += 1
                db.add(StageAttempt(run_id=run.id, stage=run.stage, number=run.attempt_no, status="RUNNING",
                                    dependency_digest=digest, lease_token=token, expires_at=db_time(db) + self.ttl))
                if use_model:
                    db.flush()
                    db.add(PlanningCall(run_id=run.id, attempt_no=run.attempt_no, status="RESERVED"))
                change_state(db, run, state_of(run).claim())
                append_event(db, run, "stage.started", attempt_no=run.attempt_no)
                return Lease(run.id, run.owner_id, run.attempt_no, token, work, digest)
        return None

    def finish(self, lease: Lease, result: Result | None) -> bool:
        with self.sessions.begin() as db:
            user = _lock_owner(db, lease.owner_id)
            run, attempt = _locked_attempt(db, lease, self.mode)
            if isinstance(lease.work, planning.PlanningInput) and lease.work.stage == "S2":
                usage = lease.work.policy.usage
                if isinstance(result, planning.PlanningResult):
                    usage.observe(result.reply)
                if counts := usage.known():
                    # A cancelled or expired run still owns any usage the provider reported.
                    own_attempt = select(StageAttempt.run_id).join(Run, Run.id == StageAttempt.run_id).where(
                        Run.id == lease.run_id, Run.owner_id == lease.owner_id,
                        StageAttempt.number == lease.number, StageAttempt.lease_token == lease.token,
                    ).exists()
                    db.execute(update(PlanningCall).where(
                        PlanningCall.run_id == lease.run_id, PlanningCall.attempt_no == lease.number,
                        PlanningCall.status.in_(("SENDING", "RETURNED", "UNKNOWN")), own_attempt,
                    ).values(**counts))
            if run is None or attempt is None:
                return False
            now = db_time(db)
            expired = attempt.expires_at <= now
            disabled = user is None or not user.enabled
            if self.mode == "planning" and run.stage == "S2":
                call = db.get(PlanningCall, run.id)
                if call is None or call.attempt_no != attempt.number:
                    _fail(db, run, "MODEL_RESERVATION_MISSING", attempt, now)
                    return False
                dispatched = call.status == "SENDING"
                reply = result.reply if dispatched and not expired and isinstance(result, planning.PlanningResult) else None
                call.status = "RETURNED" if reply is not None else ("UNKNOWN" if dispatched else "NOT_SENT")
                if run.status == "CANCELLING":
                    _settle(db, run, attempt, now, State("CANCELLED", run.stage), "CANCELLED")
                    return False
                if expired or disabled or not dispatched or not isinstance(result, planning.PlanningResult):
                    code = "MODEL_CALL_UNCERTAIN" if dispatched else "MODEL_CALL_NOT_SENT"
                    _fail(db, run, code, attempt, now)
                    return False
                if result.error_code or result.output is None or reply is None:
                    call.feedback = list(result.feedback) if result.feedback else None
                    _fail(db, run, result.error_code or "MODEL_CALL_UNCERTAIN", attempt, now)
                    return False
                result = result.output
            else:
                settlement = state_of(run).settle_preview(expired=expired, disabled=disabled)
                if settlement is not None:
                    _settle(db, run, attempt, now, *settlement)
                    return False
            try:
                work, digest = stage_inputs(db, run)
            except WorkflowError:
                _fail(db, run, "CHECKPOINT_INVALID", attempt, now)
                return False
            if work != lease.work or digest != lease.dependency_digest:
                _fail(db, run, "CHECKPOINT_INVALID", attempt, now)
                return False
            expects_questions = work.stage == "S1" and work.answers is None
            if expects_questions and isinstance(result, QuestionSet):
                attempt.status, attempt.ended_at = "WAITING_USER", now
                change_state(db, run, state_of(run).wait())
                offer_decision(db, run, result)
                return True
            if (expects_questions or not isinstance(result, StageOutput)
                    or (work.stage == "S2") != (result.plan is not None)
                    or (result.plan is not None and (result.plan.machine_range is not None) != (self.mode == "planning"))):
                _fail(db, run, "STAGE_RESULT_INVALID", attempt, now)
                return False
            output = result.model_dump(mode="json")
            checkpoint_digest = content_digest({"dependency": digest, "output": output})
            db.add(Checkpoint(run_id=run.id, stage=run.stage, attempt_no=attempt.number,
                              dependency_digest=digest, digest=checkpoint_digest, output=output))
            attempt.status, attempt.ended_at = "COMPLETED", now
            if work.stage == "S6":
                change_state(db, run, state_of(run).finish_preview())
            else:
                change_state(db, run, state_of(run).wait())
            append_event(db, run, "stage.completed", attempt_no=attempt.number)
            if work.stage != "S6":
                plan = store_plan(db, run, result.plan) if result.plan is not None else None
                digest = plan.digest if plan else checkpoint_digest
                card = (planning.planning_approval(work.stage, result, digest, work.policy)
                        if isinstance(work, planning.PlanningInput) else approval_for(work.stage, result, digest))
                offer_decision(db, run, card)
            return True

    def renew(self, lease: Lease) -> bool:
        """Renew live work only. No renewal across pause/cancel/expiry."""
        with self.sessions.begin() as db:
            user = _lock_owner(db, lease.owner_id)
            run, attempt = _locked_attempt(db, lease, self.mode)
            now = db_time(db)
            if (user is None or not user.enabled or run is None or run.status != "RUNNING"
                    or attempt is None or attempt.expires_at <= now):
                return False
            attempt.expires_at = now + self.ttl
            return True

    def recover_expired(self) -> int:
        with self.sessions.begin() as db:
            now = db_time(db)
            runs = db.scalars(select(Run).join(StageAttempt, and_(StageAttempt.run_id == Run.id,
                                                                 StageAttempt.number == Run.attempt_no)).where(
                Run.execution_mode == self.mode, Run.status.in_(CLAIMED), StageAttempt.expires_at <= now,
            ).order_by(StageAttempt.expires_at, Run.id).limit(32).with_for_update(of=Run, skip_locked=True)).all()
            recovered = 0
            for run in runs:
                attempt = db.get(StageAttempt, (run.id, run.attempt_no))
                if attempt is None or attempt.status != "RUNNING" or attempt.expires_at > now:
                    continue
                if self.mode == "planning" and run.stage == "S2":
                    call = db.get(PlanningCall, run.id)
                    sent = call is not None and call.status == "SENDING"
                    if call is not None:
                        call.status = "UNKNOWN" if sent else "NOT_SENT"
                    if run.status != "CANCELLING":
                        _fail(db, run, "MODEL_CALL_UNCERTAIN" if sent else "MODEL_CALL_NOT_SENT", attempt, now)
                        recovered += 1
                        continue
                settlement = state_of(run).settle_preview(expired=True)
                if settlement is not None:
                    _settle(db, run, attempt, now, *settlement)
                    recovered += 1
            return recovered


class PreviewScheduler(StageScheduler):
    mode = "preview"

    def __init__(self, sessions: sessionmaker[Session], *, lease_seconds: int = 30):
        super().__init__(sessions, lease_seconds=lease_seconds)

    def tick(self, execute: Callable[[PreviewInput], StageOutput | QuestionSet] = execute_preview) -> bool:
        self.recover_expired()
        lease = self.claim()
        if lease is None:
            return False
        assert isinstance(lease.work, PreviewInput)
        try:
            result = execute(lease.work)
        except Exception:
            result = None
        self.finish(lease, result)
        return True


class PlanningScheduler(StageScheduler):
    mode = "planning"

    def __init__(self, sessions: sessionmaker[Session], transport: planning.ModelTransport | None = None, *,
                 lease_seconds: int = 120, settings=None):
        super().__init__(sessions, lease_seconds=lease_seconds)
        self.transport = transport
        self.settings = settings

    def _begin_send(self, lease: Lease) -> bool:
        """The durable SENDING transition is made before dispatch, never retried after a crash."""
        with self.sessions.begin() as db:
            active = self._authorized_call(db, lease, "RESERVED")
            if active is None:
                return False
            _, call = active
            from ..provenance import capture

            call.prompt_revision, call.knowledge_refs = capture(db, planning.SYSTEM, planning.model_input(lease.work))
            call.status = "SENDING"
            call.dispatched_at = db_time(db)
            return True

    def _authorized_call(self, db, lease, expected_status):
        user = _lock_owner(db, lease.owner_id)
        run, attempt = _locked_attempt(db, lease, self.mode)
        if (user is None or not user.enabled or run is None or run.status != "RUNNING"
                or run.stage != "S2" or attempt is None or attempt.expires_at <= db_time(db)):
            return None
        call = db.get(PlanningCall, run.id)
        if call is None or call.attempt_no != attempt.number or call.status != expected_status:
            return None
        try:
            work, digest = stage_inputs(db, run)
        except WorkflowError:
            return None
        return (run, call) if work == lease.work and digest == lease.dependency_digest else None

    def _publish_draft(self, lease: Lease, draft: PlanningDraft) -> None:
        with self.sessions.begin() as db:
            active = self._authorized_call(db, lease, "SENDING")
            if active is None:
                raise WorkflowError("PLANNING_STREAM_STOPPED", "当前规划已停止。")
            run, _ = active
            append_event(db, run, "planning.draft", attempt_no=lease.number,
                         planning_draft=draft.model_dump(mode="json", exclude_none=True))

    def tick(self) -> bool:
        self.recover_expired()
        lease = self.claim()
        if lease is None:
            return False
        assert isinstance(lease.work, planning.PlanningInput)
        result = None
        try:
            with ExitStack() as stack:
                transport = self.transport
                if lease.work.stage == "S2" and transport is None:
                    from ..planning_transport import OpenAIPlanningTransport
                    from ..provider_client import revision_client

                    client = stack.enter_context(revision_client(self.sessions, lease.work.policy.revision,
                                                                lease.owner_id, self.settings, task_id=lease.run_id))
                    transport = OpenAIPlanningTransport(client)
                if lease.work.stage == "S1" or self._begin_send(lease):
                    if lease.work.stage == "S2" and getattr_static(transport, "stream", None) is not None:
                        progress = DraftProgress(lease.work.answers, lambda draft: self._publish_draft(lease, draft))
                        transport = partial(transport.stream, on_prefix=progress)
                    result = planning.execute_planning(lease.work, transport)
        except Exception:
            # Do not persist SDK exception strings or private content.
            pass
        self.finish(lease, result)
        return True


def _lock_owner(db: Session, owner_id: UUID) -> User | None:
    # Same lock order as authenticated Web writes: owner first, then run.
    return db.scalar(select(User).where(User.id == owner_id).with_for_update(read=True))


def _locked_attempt(db: Session, lease: Lease, mode: str) -> tuple[Run | None, StageAttempt | None]:
    run = db.scalar(select(Run).where(Run.id == lease.run_id, Run.owner_id == lease.owner_id,
                                     Run.execution_mode == mode).with_for_update())
    if run is None or run.status not in CLAIMED or run.attempt_no != lease.number or run.stage != lease.work.stage:
        return None, None
    attempt = db.get(StageAttempt, (run.id, lease.number))
    if (attempt is None or attempt.status != "RUNNING" or attempt.lease_token != lease.token
            or attempt.dependency_digest != lease.dependency_digest or attempt.stage != run.stage):
        return None, None
    return run, attempt


def _settle(db: Session, run: Run, attempt: StageAttempt, now, state: State, outcome: str) -> None:
    attempt.status, attempt.ended_at = outcome, now
    change_state(db, run, state)
    if outcome == "INTERRUPTED":
        append_event(db, run, "stage.interrupted", attempt_no=attempt.number)


def _fail(db: Session, run: Run, code: str, attempt: StageAttempt | None = None, now=None) -> None:
    if attempt is not None:
        attempt.status, attempt.error_code, attempt.ended_at = "FAILED", code, now
    run.error_code = code
    change_state(db, run, State(status="FAILED", stage=run.stage))
    append_event(db, run, "stage.failed", error_code=code)
