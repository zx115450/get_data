"""一次编码执行链共享的模型调用预算（不含 Range/Planner）。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


class CodingBudgetExceeded(RuntimeError):
    pass


@dataclass
class CodingBudget:
    max_calls: int = 60
    used_calls: int = 0

    def consume(self) -> None:
        if self.used_calls >= self.max_calls:
            raise CodingBudgetExceeded(f"编码链模型调用预算用尽：{self.used_calls}/{self.max_calls}")
        self.used_calls += 1


_active_budget: ContextVar[CodingBudget | None] = ContextVar("coding_budget", default=None)


@contextmanager
def coding_budget_scope(budget: CodingBudget):
    token = _active_budget.set(budget)
    try:
        yield
    finally:
        _active_budget.reset(token)


def consume_coding_call() -> None:
    budget = _active_budget.get()
    if budget is not None:
        budget.consume()
