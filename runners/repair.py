"""普通生成阶段的单一验收/修复状态机；所有修复共享预算。"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Literal

from agent import call_chain
from agent.budget import CodingBudget, coding_budget_scope

RepairAction = Literal["fix", "rewrite", "stop"]


@dataclass(frozen=True)
class FailureReport:
    category: str
    artifact: str
    text: str
    signature: str

    @classmethod
    def parse(cls, text: str) -> "FailureReport":
        evidence = [line.strip() for line in text.splitlines() if line.strip().lower().startswith(("fail", "error"))]
        # 只用真正错误行做路由，避免后附的「TIMEOUT 请检查」等通用建议冒充实际失败。
        low = "\n".join(evidence).lower() if evidence else text.lower()
        if any(s in low for s in ("截断", "缺少必填参数 content", "json 解析失败", "recovered")):
            category = "content"
        elif any(s in low for s in ("未编译", "编译失败", "compile", "undefined reference", "was not declared")):
            category = "compile"
        elif any(s in low for s in ("timeout", "memory_limit", "memory limit", "stack_overflow")):
            category = "performance"
        elif any(s in low for s in ("unused key", "registergen", "no edge", "edge_case", "缺少分支")):
            category = "contract"
        elif "validate" in low or "validator" in low:
            category = "validation"
        else:
            category = "runtime"
        artifact = "validator" if "validator" in low or "validate" in low else "gen"
        if category == "content":
            artifact = "validator" if "write_validate" in low else "gen"
        if "std" in low and category == "performance":
            artifact = "std"
        # 标题/耗时/seed 不应让相同根因绕过重复失败上限。
        lines = [line.lower() for line in evidence]
        normalized = re.sub(r"\d+(?:\.\d+)?", "#", "\n".join(sorted(set(lines))) or low)
        signature = hashlib.sha256(f"{category}:{artifact}:{normalized}".encode()).hexdigest()
        return cls(category, artifact, text, signature)

    def prompt_block(self) -> str:
        return (
            f"【修复路由】category={self.category}; artifact={self.artifact}\n"
            "先修失败侧；不修改题目合法约束。content/compile 是交付或编译问题，不等同于策略需要重设计。\n"
        )


@dataclass
class RepairPolicy:
    max_repairs: int = 4
    max_rewrites: int = 2
    repairs: int = 0
    rewrites: int = 0
    seen: Counter = field(default_factory=Counter)

    def next_action(self, failure: FailureReport) -> RepairAction:
        self.seen[failure.signature] += 1
        if self.repairs >= self.max_repairs:
            return "stop"
        repeated = self.seen[failure.signature]
        # 同一失败至多经历一次局部修复和一次骨架升级，避免反复同提示空转。
        if repeated >= 3:
            return "stop"
        rewrite = failure.category in {"performance", "contract"} or repeated >= 2
        if rewrite:
            if self.rewrites >= self.max_rewrites:
                return "stop"
            self.rewrites += 1
        self.repairs += 1
        return "rewrite" if rewrite else "fix"


@dataclass(frozen=True)
class ExecutionResult:
    status: Literal["passed", "failed", "budget_exhausted"]
    summary: str
    last_check: str
    repairs: int
    model_calls: int


def execute_repairs(
    *,
    initial_verification,
    repair: Callable[[RepairAction, FailureReport, int], object],
    fast_check: Callable[[object], str],
    full_check: Callable[[], str],
    on_check: Callable[[str], None],
    on_progress: Callable[[str], None],
    budget: CodingBudget,
    policy: RepairPolicy | None = None,
) -> ExecutionResult:
    """fast 合格才进入 full；full 首次失败后修复成功仍必须重新 full。"""
    policy = policy or RepairPolicy()
    verification = initial_verification
    while True:
        on_progress("确认快速自检（仅有效凭证可复用）")
        with call_chain.span("job.verify", tier="fast") as check_span:
            check = fast_check(verification)
            if not check.startswith("OK"):
                check_span.set_status_error()
        on_check(check)
        if check.startswith("OK"):
            on_progress("执行交付前完整自检（不复用 fast）")
            with call_chain.span("job.verify", tier="full") as check_span:
                check = full_check()
                if not check.startswith("OK"):
                    check_span.set_status_error()
            on_check(check)
            if check.startswith("OK"):
                return ExecutionResult("passed", "完整自检通过", check, policy.repairs, budget.used_calls)
        failure = FailureReport.parse(check)
        if budget.used_calls >= budget.max_calls:
            return ExecutionResult("budget_exhausted", "编码链模型调用预算用尽", check, policy.repairs, budget.used_calls)
        action = policy.next_action(failure)
        if action == "stop":
            return ExecutionResult("failed", "修复总预算耗尽或同一失败反复出现", check, policy.repairs, budget.used_calls)
        on_progress(f"修复 {policy.repairs}/{policy.max_repairs}：{action}，{failure.category}/{failure.artifact}")
        with call_chain.span("job.repair", action=action, attempt=policy.repairs), coding_budget_scope(budget):
            verification = repair(action, failure, policy.repairs)
