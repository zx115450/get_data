"""Short transactions; callers must hold the run row lock before modifying the aggregate."""
from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Checkpoint, Decision, ModelConfigRevision, PlanRevision, PlanningCall, ProblemRevision, Run, RunEvent, StageAttempt
from ..security import content_digest
from . import planning
from .contracts import ApprovalCard, DataPlan, DecisionCard, DecisionRequest, QuestionSet, StageOutput
from .preview import EXECUTOR_VERSION, PreviewInput, approval_for, validate_answers
from .state import MAX_PLAN_REVISIONS, NEXT, PREVIOUS, TERMINAL, State, TransitionError

CARDS = TypeAdapter(DecisionCard)


class WorkflowError(ValueError):
    def __init__(self, code: str, message: str, *, http_status: int = 409):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def db_time(db: Session):
    # Read wall clock after acquiring locks so a transaction that waited cannot publish an expired lease.
    return db.scalar(select(func.clock_timestamp()))


def state_of(run: Run) -> State:
    return State(run.status, run.stage, run.resume_status)


def append_event(db: Session, run: Run, kind: str, **payload) -> None:
    run.last_event_seq += 1
    db.add(RunEvent(run_id=run.id, seq=run.last_event_seq, run_version=run.version, kind=kind,
                    request_id=db.info.get("request_id"),
                    payload={"status": run.status, "stage": run.stage, **payload}))


def pending_decision(db: Session, run: Run) -> Decision | None:
    return db.scalar(select(Decision).where(Decision.run_id == run.id, Decision.status == "PENDING"))


def change_state(db: Session, run: Run, state: State) -> None:
    run.status, run.stage, run.resume_status = state.status, state.stage, state.resume_status
    run.version += 1
    append_event(db, run, "run.finished" if state.status in TERMINAL else "run.state_changed")
    if state.status in TERMINAL:
        pending = pending_decision(db, run)
        if pending is not None:
            pending.status = "INVALIDATED"
            pending.resolved_at = db_time(db)
            append_event(db, run, "decision.resolved", decision_id=str(pending.id), outcome=pending.status)


def command(db: Session, run: Run, action: Literal["pause", "resume", "cancel"]) -> None:
    if (action == "pause" and run.execution_mode == "planning" and run.status == "RUNNING"
            and db.get(PlanningCall, run.id) is not None):
        raise WorkflowError("PLANNING_CALL_IN_PROGRESS", "模型请求已预留，请等待返回或取消；不能暂停后重新发送。")
    try:
        state = state_of(run).command(action)
    except TransitionError:
        code = "RUN_TERMINAL" if run.status in TERMINAL else "INVALID_TRANSITION"
        raise WorkflowError(code, "当前运行状态不允许该操作。") from None
    if action == "resume" and run.execution_mode != "record_only" and state.status == "QUEUED":
        stage_inputs(db, run)
    change_state(db, run, state)


def _card_digest(run_id: UUID, stage: str, input_revision: int, config_revision: int | None,
                 plan_revision: int | None, card: dict) -> str:
    return content_digest({"run": str(run_id), "stage": stage, "input": input_revision, "config": config_revision,
                           "plan": plan_revision, "card": card})


def offer_decision(db: Session, run: Run, card: QuestionSet | ApprovalCard) -> None:
    payload = card.model_dump(mode="json")
    decision = Decision(id=uuid4(), run_id=run.id, stage=run.stage, input_revision=run.input_revision,
                        config_revision=run.config_revision, plan_revision=run.plan_revision, kind=card.kind,
                        status="PENDING", card=payload, fingerprint=_card_digest(
                            run.id, run.stage, run.input_revision, run.config_revision, run.plan_revision, payload,
                        ))
    db.add(decision)
    append_event(db, run, "decision.created", decision_id=str(decision.id), decision_kind=decision.kind)


def _invalid_dependency() -> WorkflowError:
    return WorkflowError("CHECKPOINT_INVALID", "前置结果或授权的完整性检查未通过，请新建运行。")


def checked_checkpoint(db: Session, run: Run, stage: str) -> Checkpoint:
    checkpoint = db.get(Checkpoint, (run.id, stage))
    if checkpoint is None or checkpoint.digest != content_digest({"dependency": checkpoint.dependency_digest,
                                                                  "output": checkpoint.output}):
        raise _invalid_dependency()
    attempt = db.get(StageAttempt, (run.id, checkpoint.attempt_no))
    if (attempt is None or attempt.status != "COMPLETED" or attempt.stage != stage
            or attempt.dependency_digest != checkpoint.dependency_digest):
        raise _invalid_dependency()
    return checkpoint


def planning_policy(db: Session, run: Run) -> planning.Policy:
    config = db.get(ModelConfigRevision, run.config_revision) if run.config_revision is not None else None
    if run.planning_scope == planning.EXECUTOR_VERSION:
        try:
            return planning.Policy.from_revision(config, run.owner_id)
        except ValueError:
            pass
    raise WorkflowError("PLANNING_SCOPE_CHANGED", "模型或资料发送范围不再匹配已授权版本，请新建运行。")


def _validate_answers(run: Run, card: QuestionSet, answers: dict) -> None:
    validate_answers(card, answers)
    if run.execution_mode == "planning":
        planning.validate_planning_answers(answers)


def checked_plan(db: Session, run: Run) -> tuple[DataPlan, PlanRevision]:
    record = db.get(PlanRevision, (run.id, run.plan_revision)) if run.plan_revision is not None else None
    if record is None or record.digest != content_digest(record.plan):
        raise _invalid_dependency()
    try:
        plan = DataPlan.model_validate(record.plan)
    except ValidationError:
        raise _invalid_dependency() from None
    if (plan.machine_range is not None) != (run.execution_mode == "planning"):
        raise _invalid_dependency()
    return plan, record


def store_plan(db: Session, run: Run, plan: DataPlan, *, reason: str | None = None) -> PlanRevision:
    number = (run.plan_revision or 0) + 1
    if number > MAX_PLAN_REVISIONS:
        raise WorkflowError("PLAN_REVISION_LIMIT", "本次演练的方案修订次数已用完，请批准、取消或新建运行。")
    payload = plan.model_dump(mode="json")
    record = PlanRevision(run_id=run.id, number=number, plan=payload, digest=content_digest(payload), reason=reason)
    run.plan_revision = number
    db.add(record)
    append_event(db, run, "plan.updated", plan_revision=number)
    return record


def _stored_card(run: Run, decision: Decision) -> QuestionSet | ApprovalCard:
    if (decision.input_revision != run.input_revision or decision.config_revision != run.config_revision
            or decision.fingerprint != _card_digest(run.id, decision.stage, decision.input_revision,
                                                    decision.config_revision, decision.plan_revision, decision.card)):
        raise _invalid_dependency()
    try:
        return CARDS.validate_python(decision.card)
    except ValidationError:
        raise _invalid_dependency() from None


def _approval_digest(db: Session, run: Run, stage: str) -> str:
    checkpoint = checked_checkpoint(db, run, stage)
    return checked_plan(db, run)[1].digest if stage == "S2" else checkpoint.digest


def resolve(db: Session, run: Run, decision_id: UUID, request: DecisionRequest, actor_id: UUID) -> None:
    decision = db.get(Decision, decision_id)
    if decision is None or decision.run_id != run.id:
        raise WorkflowError("NOT_FOUND", "未找到对象。", http_status=404)
    if (run.status != "WAITING_USER" or decision.status != "PENDING"
            or decision.stage != run.stage or decision.plan_revision != run.plan_revision
            or decision.fingerprint != request.fingerprint):
        raise WorkflowError("DECISION_STALE", "确认卡已失效或当前运行已暂停，请刷新后查看。")
    card = _stored_card(run, decision)
    plan = None
    is_planning = run.execution_mode == "planning"
    if request.action == "answer" and isinstance(card, QuestionSet):
        try:
            _validate_answers(run, card, request.answers)
        except ValueError as e:
            raise WorkflowError("INVALID_ANSWERS", str(e), http_status=422) from None
        state, outcome = state_of(run).answer(), "ANSWERED"
    elif request.action == "approve" and isinstance(card, ApprovalCard):
        final_plan = is_planning and run.stage == "S2"
        target = None if final_plan else NEXT.get(run.stage)
        if card.next_stage != target or card.output_digest != _approval_digest(db, run, run.stage):
            raise _invalid_dependency()
        if final_plan:
            state = state_of(run).accept_plan()
        elif target is not None:
            if is_planning:
                policy = planning_policy(db, run)
                if card != planning.planning_approval(run.stage, card.summary, card.output_digest, policy):
                    raise _invalid_dependency()
            state = state_of(run).approve(target)
        else:
            raise _invalid_dependency()
        outcome = "APPROVED"
    elif request.action == "revise_plan" and isinstance(card, ApprovalCard) and run.stage == "S2":
        if card.output_digest != _approval_digest(db, run, "S2"):
            raise _invalid_dependency()
        current, _ = checked_plan(db, run)
        if is_planning and (current.total_files != request.allocation.total_files or
                            {a.category for a in current.allocations} != {a.category for a in request.allocation.allocations}):
            raise WorkflowError("PLAN_SCOPE_CHANGED", "需保留原文件总数与必需覆盖；改变范围请新建规划。", http_status=422)
        try:
            plan = DataPlan(**request.allocation.model_dump(), comparison=current.comparison, judge=current.judge,
                            note=current.note, machine_range=current.machine_range, range_evidence=current.range_evidence)
        except ValidationError:
            raise WorkflowError("PLAN_RANGE_MISMATCH", "边界分配不足以覆盖 range.json 中的边界类型。", http_status=422) from None
        if plan == current:
            raise WorkflowError("PLAN_UNCHANGED", "新分配与当前版本一致。", http_status=422)
        state, outcome = state_of(run), "SUPERSEDED"
    elif request.action == "reject":
        state, outcome = state_of(run).command("cancel"), "REJECTED"
    else:
        raise WorkflowError("DECISION_ACTION_INVALID", "当前卡片不支持该操作。", http_status=422)
    decision.status = outcome
    decision.response = request.model_dump(mode="json", exclude={"expected_version", "fingerprint"})
    decision.resolved_at = db_time(db)
    decision.answered_by = actor_id
    change_state(db, run, state)
    append_event(db, run, "decision.resolved", decision_id=str(decision.id), outcome=outcome)
    if plan is not None:
        # Release the partial unique index slot before inserting the replacement gate.
        db.flush()
        replacement = store_plan(db, run, plan, reason=request.reason)
        summary = StageOutput(title="数据分配方案已修订", plan=plan,
                              details=[f"用户修改说明：{request.reason}"[:1000], "修订尚未批准，旧确认卡已失效。"])
        updated = (planning.planning_approval("S2", summary, replacement.digest, planning_policy(db, run))
                   if is_planning else approval_for("S2", summary, replacement.digest))
        offer_decision(db, run, updated)


def stage_inputs(db: Session, run: Run) -> tuple[PreviewInput | planning.PlanningInput, str]:
    """Resolve effective dependencies from immutable records. Never read any mutable problem title/revision pointer."""
    materials = db.get(ProblemRevision, (run.problem_id, run.input_revision))
    if materials is None or materials.digest != content_digest(materials.materials):
        raise _invalid_dependency()
    is_planning = run.execution_mode == "planning"
    if run.execution_mode == "record_only" or (is_planning and run.stage not in ("S1", "S2")):
        raise _invalid_dependency()
    policy = planning_policy(db, run) if is_planning else None
    setup = {"execution": planning.EXECUTOR_VERSION if is_planning else EXECUTOR_VERSION,
             "run": str(run.id), "input": materials.digest, "goal": run.goal, "stage": run.stage}
    if policy:
        setup["policy"] = {"revision": run.config_revision, "model": policy.model, "max_output_tokens": policy.max_output_tokens}
        if policy.personal:
            setup["policy"]["destination"] = policy.destination
    clarification = db.scalar(select(Decision).where(Decision.run_id == run.id, Decision.stage == "S1",
                                                     Decision.kind == "questions", Decision.status == "ANSWERED"))
    answers = None
    if clarification is not None:
        card = _stored_card(run, clarification)
        if not isinstance(card, QuestionSet) or clarification.answered_by != run.owner_id or not clarification.response:
            raise _invalid_dependency()
        answers = clarification.response.get("answers")
        if not isinstance(answers, dict):
            raise _invalid_dependency()
        try:
            _validate_answers(run, card, answers)
        except ValueError:
            raise _invalid_dependency() from None
        setup["answers"] = {"fingerprint": clarification.fingerprint, "values": answers}
    previous = PREVIOUS.get(run.stage)
    plan = None
    summary: tuple[str, ...] = ()
    if previous is not None:
        checkpoint = checked_checkpoint(db, run, previous)
        approved = db.scalar(select(Decision).where(Decision.run_id == run.id, Decision.stage == previous,
                                                    Decision.kind == "approval", Decision.status == "APPROVED"))
        if (approved is None or approved.answered_by != run.owner_id or answers is None
                or approved.plan_revision != run.plan_revision):
            raise _invalid_dependency()
        card = _stored_card(run, approved)
        if (not isinstance(card, ApprovalCard) or card.next_stage != run.stage
                or card.output_digest != _approval_digest(db, run, previous)):
            raise _invalid_dependency()
        setup["approved"] = str(approved.id)
        setup["previous_checkpoint"] = checkpoint.digest
        if policy is not None:
            try:
                summary = tuple(StageOutput.model_validate(checkpoint.output).details)
            except ValidationError:
                raise _invalid_dependency() from None
            if card != planning.planning_approval(previous, card.summary, card.output_digest, policy):
                raise _invalid_dependency()
        elif run.stage != "S2":
            plan, record = checked_plan(db, run)
            setup["plan"] = {"number": record.number, "digest": record.digest}
    if policy is not None:
        work = planning.PlanningInput(run.stage, planning.PlanningSource.from_revision(materials.materials, run.goal),
                                      policy, answers, summary)
        if run.stage == "S2":
            try:
                planning.model_input(work)
            except ValueError:
                raise WorkflowError("PLANNING_INPUT_LIMIT", "本次规划资料超过发送上限；未调用模型。") from None
        return work, content_digest(setup)
    return PreviewInput(stage=run.stage, answers=answers, plan=plan), content_digest(setup)
