"""Run state machine shared by HTTP commands and worker transactions."""
from dataclasses import dataclass, replace
from typing import Literal

Stage = Literal["S1", "S2", "S4", "S5", "S6"]
STAGES: tuple[Stage, ...] = ("S1", "S2", "S4", "S5", "S6")
NEXT = {stage: STAGES[index + 1] for index, stage in enumerate(STAGES[:-1])}
PREVIOUS = {target: source for source, target in NEXT.items()}

Status = Literal[
    "QUEUED", "RUNNING", "WAITING_USER", "PAUSING", "PAUSED", "CANCELLING",
    "INTERRUPTED", "CANCELLED", "FAILED", "PREVIEW_DONE", "PLAN_READY",
]
ExecutionMode = Literal["record_only", "preview", "planning"]
ACTIVE = ("QUEUED", "RUNNING", "WAITING_USER", "PAUSING", "PAUSED", "CANCELLING", "INTERRUPTED")
TERMINAL = ("CANCELLED", "FAILED", "PREVIEW_DONE", "PLAN_READY")
CLAIMED = ("RUNNING", "PAUSING", "CANCELLING")
MAX_STAGE_ATTEMPTS = 5
MAX_PLAN_REVISIONS = 20


class TransitionError(ValueError):
    pass


@dataclass(frozen=True)
class State:
    status: Status = "QUEUED"
    stage: Stage = "S1"
    resume_status: Literal["QUEUED", "WAITING_USER", "INTERRUPTED"] | None = None

    def command(self, action: Literal["pause", "resume", "cancel"]) -> "State":
        if action == "pause":
            if self.status == "RUNNING":
                return replace(self, status="PAUSING")
            if self.status in ("QUEUED", "WAITING_USER", "INTERRUPTED"):
                return replace(self, status="PAUSED", resume_status=self.status)
        elif action == "resume":
            if self.status == "INTERRUPTED":
                return replace(self, status="QUEUED")
            if self.status == "PAUSED" and self.resume_status:
                return replace(self, status=self.resume_status, resume_status=None)
        elif action == "cancel":
            if self.status in ("RUNNING", "PAUSING"):
                return replace(self, status="CANCELLING")
            if self.status in ("QUEUED", "WAITING_USER", "PAUSED", "INTERRUPTED"):
                return replace(self, status="CANCELLED", resume_status=None)
        raise TransitionError(f"cannot {action} from {self.status}")

    def claim(self) -> "State":
        if self.status != "QUEUED":
            raise TransitionError("only a queued stage can be claimed")
        return replace(self, status="RUNNING")

    def wait(self) -> "State":
        if self.status != "RUNNING":
            raise TransitionError("only a running attempt can create a gate")
        return replace(self, status="WAITING_USER")

    def answer(self) -> "State":
        if self.status != "WAITING_USER" or self.stage != "S1":
            raise TransitionError("only S1 can resume after a clarification")
        return replace(self, status="QUEUED")

    def approve(self, target: Stage) -> "State":
        if self.status != "WAITING_USER" or NEXT.get(self.stage) != target:
            raise TransitionError("approval does not authorize that stage")
        return State("QUEUED", target)

    def accept_plan(self) -> "State":
        if self.status != "WAITING_USER" or self.stage != "S2":
            raise TransitionError("only a reviewed S2 plan can become ready")
        return replace(self, status="PLAN_READY")

    def finish_preview(self) -> "State":
        if self.status != "RUNNING" or self.stage != "S6":
            raise TransitionError("only S6 may finish the preview")
        return replace(self, status="PREVIEW_DONE")

    def settle_preview(self, *, expired: bool = False, disabled: bool = False) -> tuple["State", str] | None:
        """A preview never owns a subprocess, so expiry can fence it without external cleanup."""
        if self.status == "CANCELLING":
            return replace(self, status="CANCELLED"), "CANCELLED"
        if self.status == "PAUSING" or (self.status == "RUNNING" and disabled):
            retry = "INTERRUPTED" if expired else "QUEUED"
            return replace(self, status="PAUSED", resume_status=retry), ("INTERRUPTED" if expired else "PAUSED")
        if self.status == "RUNNING" and expired:
            return replace(self, status="INTERRUPTED"), "INTERRUPTED"
        return None
