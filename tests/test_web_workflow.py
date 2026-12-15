from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from server.web.event_cursor import MAX_SEQUENCE, needs_snapshot, parse_cursor
from server.web.workflow.contracts import AllocationPlan, DecisionRequest, StageOutput
from server.web.workflow.preview import PreviewInput, approval_for, execute_preview, questions, validate_answers
from server.web.workflow.state import NEXT, STAGES, State, TransitionError

ANSWERS = {"total_files": 7, "coverage": ["small", "boundary", "random"], "comparison": "tokens", "note": "无"}


def test_preview_requires_four_distinct_approvals_after_clarification():
    state = State().claim()
    assert execute_preview(PreviewInput("S1")) == questions()
    state = state.wait()
    with pytest.raises(TransitionError):
        state.claim()
    validate_answers(questions(), ANSWERS)
    state = state.answer().claim()
    plan = None
    targets = []
    for stage in STAGES:
        assert state.stage == stage
        result = execute_preview(PreviewInput(stage, ANSWERS, plan))
        assert isinstance(result, StageOutput)
        if stage == "S2":
            plan = result.plan
            assert plan is not None
            counts = [item.count for item in plan.allocations]
            assert counts == [3, 2, 2]
        if stage == "S6":
            assert state.finish_preview().status == "PREVIEW_DONE"
            assert "不属于造数成功" in result.details[0]
        else:
            with pytest.raises(TransitionError):
                state.approve(NEXT[stage])  # Cannot approve before the stage commits results.
            state = state.wait()
            gate = approval_for(stage, result, "a" * 64)
            targets.append(gate.next_stage)
            state = state.approve(gate.next_stage).claim()
    assert targets == ["S2", "S4", "S5", "S6"]


@pytest.mark.parametrize("change", [
    {"total_files": 2}, {"total_files": True}, {"total_files": "7"}, {"total_files": 201},
    {"coverage": ["small", "small"]}, {"coverage": ["unknown"]}, {"coverage": "small"},
    {"comparison": "unknown"}, {"note": " "}, {"note": "x" * 201}, {"note": "a\x00"},
    {"note": "\ud800"}, {"approve": "true"},
])
def test_answers_must_match_the_persisted_card(change):
    with pytest.raises(ValueError):
        validate_answers(questions(), {**ANSWERS, **change})


def test_plan_edits_validate_allocation_sums_and_exact_submission_shape():
    adapter = TypeAdapter(DecisionRequest)
    body = {"action": "revise_plan", "expected_version": 3, "fingerprint": "a" * 64, "reason": "覆盖边界"}
    assert adapter.validate_python({**body, "allocation": {"total_files": 3,
                                  "allocations": [{"category": "small", "count": 3}]}}).action == "revise_plan"
    for allocations in ([{"category": "small", "count": 2}],
                        [{"category": "small", "count": 1}, {"category": "small", "count": 2}],
                        [{"category": "stress", "count": "3"}]):
        with pytest.raises(ValidationError):
            AllocationPlan(total_files=3, allocations=allocations)
    with pytest.raises(ValidationError):
        adapter.validate_python({"action": "approve", "expected_version": True, "fingerprint": "a" * 64})


def test_pause_cancel_and_expiry_cannot_bypass_gates_or_publish_late_results():
    waiting = State("WAITING_USER", "S2")
    paused = waiting.command("pause")
    with pytest.raises(TransitionError):
        paused.approve("S4")
    assert paused.command("resume") == waiting
    with pytest.raises(TransitionError):
        waiting.approve("S5")
    running = State("RUNNING", "S4")
    pausing = running.command("pause")
    settled, outcome = pausing.settle_preview()
    assert (settled.status, settled.resume_status, outcome) == ("PAUSED", "QUEUED", "PAUSED")
    cancelling = pausing.command("cancel")
    assert cancelling.status == "CANCELLING"
    settled, outcome = cancelling.settle_preview(expired=True)
    assert settled == State("CANCELLED", "S4") and outcome == "CANCELLED"
    with pytest.raises(TransitionError):
        settled.command("resume")
    interrupted, _ = running.settle_preview(expired=True)
    assert interrupted == State("INTERRUPTED", "S4")
    assert interrupted.command("resume") == State("QUEUED", "S4")


def test_sse_cursor_is_run_scoped_and_resets_after_a_gap():
    run_id = uuid4()
    assert parse_cursor(run_id, None, 10) == 10
    assert parse_cursor(run_id, f"{run_id}:12", 10) == 12
    for invalid in (f"{uuid4()}:12", f"{run_id}:１", f"{run_id}:-1", f"{run_id}:{MAX_SEQUENCE + 1}", "12"):
        with pytest.raises(ValueError):
            parse_cursor(run_id, invalid, 10)
    assert not needs_snapshot(3, 5, [4, 5])
    assert not needs_snapshot(3, 8, [4, 5])
    assert not needs_snapshot(8, 8, [])
    assert needs_snapshot(3, 5, [5])
    assert needs_snapshot(3, 7, [4, 6, 7])
    assert needs_snapshot(3, 5, [])
    assert needs_snapshot(7, 5, [])
