"""Prompt assembly (build_* APIs)."""
from __future__ import annotations

from functools import lru_cache

from .core import (
    BASE_GEN_RULES_CORE,
    BASE_VAL_RULES,
    CLI_CONTRACT,
    COMMON_CORE,
    MULTI_TEST,
    PERF,
    RANGE_CONTRACT,
    RANGE_ONLY_CORE,
    RND_NEXT_API_CARD,
    RULES,
    SCALE,
    TOOLS_FULL,
    TOOLS_RANGE,
    WORKFLOW,
    WRITE_CONTENT_GATE,
    SOURCE_PRIORITY,
    REGULAR_IMPLEMENTATION_CONTRACT,
    SPECIAL_IMPLEMENTATION_CONTRACT,
)
from .stages import (
    CHECKER_CODER_PROMPT,
    CHECKER_PLANNER_PROMPT,
    CODER_PROMPT,
    CODER_REWRITE_PROMPT,
    _CODER_ESSENTIALS,
    FIXER_CORE,
    FIXER_RULES,
    FIXER_TOOLS,
    FIXER_WORKFLOW,
    GEN_FIXER_CORE,
    GEN_FIXER_TOOLS,
    PLANNER_PROMPT,
    REVIEWER_CORE,
    REVIEWER_RULES,
    REVIEWER_TOOLS,
    REVIEWER_WORKFLOW,
    SPECIAL_CODER_PROMPT,
    SPECIAL_FIXER_PROMPT,
    select_repair_gates,
    _GEN_API_GATE,
    _GEN_INCLUDE_PAIR,
)
from .types import _TYPE_MODULES


def _normalize_problem_types(problem_type: str | list[str] | None) -> list[str]:
    """把单字符串、逗号分隔串或列表统一成已知题型列表。"""
    from knowledge.few_shots import normalize_problem_types

    return normalize_problem_types(problem_type)


def _problem_type_key(problem_type: str | list[str] | None) -> tuple[str, ...]:
    """把 problem_type 归一化成可 hash 的 tuple，供 lru_cache 用。"""
    types = _normalize_problem_types(problem_type)
    return tuple(types)


_PERF_TYPES = frozenset({
    "tree", "weighted_tree", "graph", "weighted_graph",
    "geometry", "matrix", "range_query", "dp",
})


def _needs_perf(problem_type: str | list[str] | None, range_json: dict | None) -> bool:
    """是否注入性能硬约束模块。

    默认对树图、矩阵、大范围题启用；数组题若范围小可关闭。
    """
    types = _normalize_problem_types(problem_type)
    if any(t in _PERF_TYPES for t in types):
        return True
    if range_json is None:
        return False
    cons = range_json.get("constraints") or {}
    for value in cons.values():
        upper = (
            value.get("max") if isinstance(value, dict)
            else value[1] if isinstance(value, (list, tuple)) and len(value) == 2
            else None
        )
        if isinstance(upper, (int, float)) and not isinstance(upper, bool) and upper >= 100000:
            return True
    return False


def _needs_multi(range_json: dict | None, problem_statement: str = "", std_code: str = "") -> bool:
    """是否注入多测 + sum 约束模块。

    检测：题型含 multi_test，或 constraints 含 T/t + sum_*，或题面/标程有 T + sum 描述。
    """
    if range_json is None:
        return False
    types = _normalize_problem_types(range_json.get("problem_type"))
    if "multi_test" in types:
        return True
    cons = range_json.get("constraints") or {}
    cons_keys = {str(k).lower() for k in cons}
    has_t = "t" in cons_keys
    has_sum_cons = any("sum" in k for k in cons_keys)
    if has_t and has_sum_cons:
        return True
    text = ((problem_statement or "") + "\n" + (std_code or "")).lower()
    has_sum = any(k in text for k in ("sum", "total", "σ", "sigma"))
    return has_t and has_sum


def build_full_prompt(
    problem_type: str | list[str] | None = None,
    *,
    range_json: dict | None = None,
    problem_statement: str = "",
    std_code: str = "",
) -> str:
    """组装 gen/validator 阶段的完整 System Prompt。

    Args:
        problem_type: 题型，可传一个标识符、逗号分隔串或列表，如 tree/graph/array/geometry 等。
        range_json: 已规划好的 range.json（可能为 None）。
        problem_statement: 题面文本，用于多测检测。
        std_code: 标程源码，用于多测检测。
    """
    parts = [
        COMMON_CORE,
        WRITE_CONTENT_GATE,
        SOURCE_PRIORITY,
        REGULAR_IMPLEMENTATION_CONTRACT,
        TOOLS_FULL,
        WORKFLOW,
        CLI_CONTRACT,
        SCALE,
    ]

    if _needs_multi(range_json, problem_statement, std_code):
        parts.append(MULTI_TEST)

    if _needs_perf(problem_type, range_json):
        parts.append(PERF)

    parts.append(BASE_GEN_RULES_CORE)
    parts.append(BASE_VAL_RULES)
    parts.append(RULES)

    return _with_type_modules(parts, problem_type)


def build_range_prompt() -> str:
    """返回 range 规划阶段的短 System Prompt（保持与 range_agent 对齐）。"""
    return _range_prompt_cached()


@lru_cache(maxsize=1)
def _range_prompt_cached() -> str:
    from knowledge.few_shots import PROBLEM_TYPE_RANGE_HINT

    return "\n\n".join([
        RANGE_ONLY_CORE,
        TOOLS_RANGE,
        RANGE_CONTRACT,
        PROBLEM_TYPE_RANGE_HINT.strip(),
        "edge_cases 要覆盖最小/最大/典型边界；"
        "仅当 constraints 含 T/t 时才写 edge_Tmax（不要写 edge_T1）；无多测禁止写。",
        "只允许 write_range 与 finish；不要读文件。"
        "无已有 range 或判定需重写时：write_range 成功后立刻 finish。"
        "判定可复用时：禁止 write_range，直接 finish。"
        "每步最多一次 write_range；ERROR（缺 content / JSON 非法 / 校验失败）则下一轮整份再写，可反复直到成功。"
        "无已有文件时禁止 finish「无需重写」。",
        RULES,
    ])

def build_planner_prompt() -> str:
    """返回 Planner 阶段（单次纯文本）的 System Prompt。

    始终附带 SCALE + MULTI_TEST + PERF：小中大全组合、gen 5s 硬时限、以及 std 有效状态预算 K。
    附带 RND_NEXT_API_CARD：避免第 5 节写出 rnd.next(lo,hi,decimals) 等伪 API。
    """
    return _planner_prompt_cached()


@lru_cache(maxsize=1)
def _planner_prompt_cached() -> str:
    from .core import RND_NEXT_API_CARD

    return "\n\n".join([SOURCE_PRIORITY, PLANNER_PROMPT, RND_NEXT_API_CARD, SCALE, MULTI_TEST, PERF])

def _with_type_modules(base_parts: list[str], problem_type: str | list[str] | None = None) -> str:
    """在通用规则后追加题型模块（tree/graph 等）。

    支持多题型：会按顺序去重追加每个类型对应的 TYPE_* 模块。
    题型模块内已包含该类 API 与门禁，不再额外追加 _GEN_API_GATE_BY_TYPE。
    """
    parts = list(base_parts)
    types = _normalize_problem_types(problem_type)
    seen: set[str] = set()
    for typ in types:
        type_module = _TYPE_MODULES.get(typ)
        if type_module and typ not in seen:
            parts.append(type_module)
            seen.add(typ)
    return "\n\n".join(parts)


def build_coder_prompt(problem_type: str | list[str] | None = None) -> str:
    """返回 Coder 阶段的 System Prompt。

    门禁、性能硬点和题型说明各保留一份：CODER_PROMPT 已含样板与 validator 门禁，
    不再另贴 PERF / BASE_GEN_RULES_CORE / BASE_VAL_RULES。
    """
    return _coder_prompt_cached(_problem_type_key(problem_type))


@lru_cache(maxsize=32)
def _coder_prompt_cached(key: tuple[str, ...]) -> str:
    problem_type = list(key) if key else None
    return _with_type_modules(
        [WRITE_CONTENT_GATE, SOURCE_PRIORITY, REGULAR_IMPLEMENTATION_CONTRACT,
         CODER_PROMPT, RND_NEXT_API_CARD, _CODER_ESSENTIALS],
        problem_type,
    )


def build_coder_rewrite_prompt(
    problem_type: str | list[str] | None = None,
    failure_text: str = "",
    *,
    failure_category: str | None = None,
) -> str:
    """骨架重写：样板加本次失败对应的门禁，不再贴整份手册。"""
    return _with_type_modules(
        [WRITE_CONTENT_GATE, SOURCE_PRIORITY, REGULAR_IMPLEMENTATION_CONTRACT,
         CODER_REWRITE_PROMPT, select_repair_gates(failure_text, category=failure_category)],
        problem_type,
    )

def build_checker_planner_prompt() -> str:
    """返回 Checker Planner 阶段（纯文本）的 System Prompt。"""
    return CHECKER_PLANNER_PROMPT


@lru_cache(maxsize=1)
def build_checker_coder_prompt() -> str:
    """返回 Checker Coder 阶段（带工具）的 System Prompt。"""
    return "\n\n".join([WRITE_CONTENT_GATE, CHECKER_CODER_PROMPT])


@lru_cache(maxsize=1)
def build_reviewer_prompt() -> str:
    """返回 Reviewer Agent 的 System Prompt。"""
    return "\n\n".join([
        REVIEWER_CORE,
        REVIEWER_TOOLS,
        REVIEWER_WORKFLOW,
        REVIEWER_RULES,
    ])

@lru_cache(maxsize=1)
def build_fixer_prompt() -> str:
    """返回 Fixer Agent 的 System Prompt。"""
    return "\n\n".join([
        FIXER_CORE,
        FIXER_TOOLS,
        FIXER_WORKFLOW,
        FIXER_RULES,
    ])

def build_gen_fixer_prompt(
    problem_type: str | list[str] | None = None,
    failure_text: str = "",
    *,
    failure_category: str | None = None,
) -> str:
    """自检失败后的修复提示：只附与 failure_text 相关的门禁。

    problem_type 保留调用签名，修复轮不再把整份题型手册贴进来。
    """
    del problem_type
    return "\n\n".join([
        WRITE_CONTENT_GATE,
        SOURCE_PRIORITY,
        GEN_FIXER_CORE,
        GEN_FIXER_TOOLS,
        select_repair_gates(failure_text, category=failure_category),
    ])


def build_special_coder_prompt(problem_type: str | list[str] | None = None) -> str:
    """返回 SpecialCoder 阶段的 System Prompt。"""
    return _special_coder_prompt_cached(_problem_type_key(problem_type))


@lru_cache(maxsize=32)
def _special_coder_prompt_cached(key: tuple[str, ...]) -> str:
    # 通用题型手册包含普通 gen_plan / validator 任务，Special 只保留中立 API 卡。
    return "\n\n".join([
        WRITE_CONTENT_GATE, SOURCE_PRIORITY, SPECIAL_IMPLEMENTATION_CONTRACT,
        SPECIAL_CODER_PROMPT, RND_NEXT_API_CARD,
    ])


def build_special_fixer_prompt(problem_type: str | list[str] | None = None) -> str:
    """返回 Special Fixer 阶段的 System Prompt。"""
    return _special_fixer_prompt_cached(_problem_type_key(problem_type))


@lru_cache(maxsize=32)
def _special_fixer_prompt_cached(key: tuple[str, ...]) -> str:
    return "\n\n".join([
        WRITE_CONTENT_GATE, SOURCE_PRIORITY, SPECIAL_IMPLEMENTATION_CONTRACT,
        SPECIAL_FIXER_PROMPT, _GEN_API_GATE, RND_NEXT_API_CARD,
    ])


# 兼容旧入口：默认的完整 prompt（≈原 SYSTEM_PROMPT）
# 注意：现在默认仍包含 write_checker/use_builtin_checker，仅用于不拆 checker 的旧调用。
default_full_prompt = build_full_prompt()
