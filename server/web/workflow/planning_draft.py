"""Project only the authorized numeric allocation out of an unfinished model response."""
from collections.abc import Callable

from pydantic import Field, ValidationError, model_serializer
from pydantic_core import from_json

from ..schemas import Input
from .contracts import Allocation, Count


class PlanningDraft(Input):
    total_files: Count | None = None
    allocations: list[Allocation] = Field(max_length=4)

    @model_serializer(mode="wrap")
    def omit_unknown_total(self, handler):
        result = handler(self)
        if self.total_files is None:
            result.pop("total_files", None)
        return result


class DraftProgress:
    def __init__(self, answers, publish: Callable[[PlanningDraft], None]):
        self.total = answers["total_files"]
        self.allowed = set(answers["coverage"])
        self.publish = publish
        self.last: PlanningDraft | None = None
        self.scanned = 0
        self.updates = 0
        self.complete = False

    def __call__(self, prefix: str) -> None:
        if self.complete or self.updates >= 8:
            return
        # A numeric token at chunk EOF could still be a prefix (1 followed by 5).
        # Parse through a delimiter, and only when a new one arrives.
        end = max(prefix.rfind(char, self.scanned) for char in ",}]") + 1
        self.scanned = len(prefix)
        if not end:
            return
        try:
            obj = from_json(prefix[:end], allow_partial=True)
        except ValueError:
            return
        if not isinstance(obj, dict) or obj.get("kind") != "plan" or not isinstance(obj.get("allocation"), dict):
            return
        allocation = obj["allocation"]
        total = allocation.get("total_files")
        if "total_files" in allocation and (type(total) is not int or total != self.total):
            return
        rows = allocation.get("allocations", [])
        if not isinstance(rows, list) or len(rows) > 4:
            return
        items = []
        seen = set()
        for row in rows:
            try:
                item = Allocation.model_validate(row)
            except ValidationError:
                continue  # The final object may still be missing its count or category.
            if item.category not in self.allowed or item.category in seen:
                return
            items.append(item)
            seen.add(item.category)
        assigned = sum(item.count for item in items)
        if (total is None and not items) or assigned > self.total:
            return
        draft = PlanningDraft(total_files=total, allocations=items)
        if draft != self.last:
            self.publish(draft)
            self.last = draft
            self.updates += 1
        # Remaining constraints and evidence are for final validation only.
        self.complete = seen == self.allowed and assigned == self.total and total is not None
