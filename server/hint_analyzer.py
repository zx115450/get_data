"""分析用户的 gen_user_hint，判断意图并产出后续阶段所需素材。

输出结构：
{
  "intent": "special_construct" | "gen_strategy" | "constraint" | "mixed" | "none",
  "special_schemes": [...],          # intent 含 special_construct 时
  "gen_strategy_emphasis": "...",    # intent 含 gen_strategy 时
  "constraint_notes": [...],         # intent 含 constraint 时
  "construct_supported": true/false,
  "unsupported_reason": "..."
}
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent.llm import chat_text
from storage import job_store
from server.special_discover import (
    MAX_CANDIDATE_SCHEMES,
    SAMPLES_PER_SCHEME_DEFAULT,
    _clip_std,
    _clip_text,
    _extract_json_obj,
    _normalize_scheme,
    seal_construct_mode,
)


ANALYZE_SYSTEM = """你是算法竞赛「造数据提示词」分析器。请严格按 JSON 输出，不要 Markdown 围栏，不要解释。

任务：判断用户提示词属于哪几类意图，并产出后续阶段可直接使用的素材。

意图分类：
1. special_construct — 明确要求构造某种特殊情况/特殊样例/卡标程的测例。
   例如：「构造所有节点权值相同的树」「让标程进入最坏分支」「生成 n=1 的边界」
        「构造一条链」「构造让所有 a_i 相等的样例」。
2. gen_strategy — 针对 gen.cpp / validator.cpp 生成策略的要求，但不涉及特殊样例构造。
   例如：「常规测例必须覆盖小中大三种规模」「数值要均匀分布」「多测 T 尽量多样化」
        「保证图连通」「不要生成自环」「输出必须严格按题目格式」。
3. constraint — 其他对数据/输出的约束，需要普通生成器或 validator 保证。
   例如：「所有测例满足 sum n ≤ 1e5」「保证无重边」「保证有解」。
4. none — 空提示词或只含问候/无关内容。

输出 JSON 格式：
{
  "intent": "special_construct" | "gen_strategy" | "constraint" | "mixed" | "none",
  "special_schemes": [
    {
      "id": "snake_case英文标识",
      "title": "中文短标题",
      "why": "为什么值得造",
      "must_hold": ["可检验的性质1", "最多2条"],
      "property_checks": ["可代码化断言，与 must_hold 对应"],
      "construct_hint": "可执行构造步骤/参数骨架",
      "mutate_fields": ["仅 mutate 时：拟改字段名，1～2个"],
      "construct_mode": "mutate 或 build"
    }
  ],
  "gen_strategy_emphasis": "若 intent 含 gen_strategy：用 2~6 条 bullet 写出必须遵守的策略要点；否则空字符串",
  "constraint_notes": ["若 intent 含 constraint：列出需要普通 gen/validator 保证的约束"],
  "construct_supported": true,
  "unsupported_reason": ""
}

规则：
- 若用户同时要求特殊构造和生成策略，intent 写 "mixed"。
- special_schemes 最多 2 条；每条 must_hold ≤ 2 条，必须可代码检验。
- construct_mode 选择：
  * mutate 仅当能写清「改 ≤2 个字段且仍合法」（如全相同、极值、改权值）。
  * 存在/不存在/强图结构/树结构/区间内无某类对象 → 必须 build。
  * 不确定时默认 build。
- construct_supported：若 special_schemes 为空或 must_hold 全为空，视为不支持，unsupported_reason 写原因。
- gen_strategy_emphasis 不要复述题面，只写从用户提示词提取的、必须给 plan-agent 强调的要点。
"""


def _build_analyze_prompt(
    problem_statement: str,
    data_range_desc: str,
    output_desc: str,
    std_code: str,
    gen_user_hint: str,
    problem_type: str | list[str] | None = None,
) -> str:
    """构造给 LLM 的用户消息。"""
    pt = problem_type
    if isinstance(pt, list):
        pt = ", ".join(str(x) for x in pt if x)
    pt = (pt or "").strip()
    std = _clip_std(std_code)
    return (
        f"【题型】{pt}\n\n"
        f"【题面】\n{_clip_text(problem_statement, 2000)}\n\n"
        f"【数据范围】\n{_clip_text(data_range_desc, 1000)}\n\n"
        + (f"【输出描述】\n{_clip_text(output_desc, 600)}\n\n" if output_desc else "")
        + f"【标程】\n```\n{std}\n```\n\n"
        f"【用户提示词】\n{gen_user_hint.strip()}\n\n"
        "请分析上述提示词，按系统要求输出 JSON。"
    )


def _extract_schemes(obj: dict, user_hint: str) -> list[dict]:
    """从分析器返回的 JSON 中提取并规范化 scheme 列表。

    分析器失败或 scheme 不合法时直接返回空列表，由外层标记 construct_supported=False。
    """
    raw = obj.get("special_schemes")
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for i, r in enumerate(raw[:MAX_CANDIDATE_SCHEMES]):
        s = _normalize_scheme(r, idx=i)
        if s:
            s["source"] = "user_hint"
            s["priority"] = i + 1
            s["selected"] = True
            s["samples_per_scheme"] = SAMPLES_PER_SCHEME_DEFAULT
            mode, reason = seal_construct_mode(s, honor_force=True)
            s["construct_mode"] = mode
            s["mode_sealed_reason"] = reason
            out.append(s)
    return out


def analyze_gen_user_hint(
    job: job_store.Job,
    problem_statement: str,
    data_range_desc: str,
    output_desc: str,
    std_code: str,
    gen_user_hint: str,
    problem_type: str | list[str] | None = None,
) -> dict[str, Any]:
    """分析用户提示词并返回结构化结果。

    返回字典含：intent, special_schemes, gen_strategy_emphasis,
    constraint_notes, construct_supported, unsupported_reason。
    """
    hint = (gen_user_hint or "").strip()
    if not hint:
        return {
            "intent": "none",
            "special_schemes": [],
            "gen_strategy_emphasis": "",
            "constraint_notes": [],
            "construct_supported": True,
            "unsupported_reason": "",
        }

    job_store.add_progress(job, "【HintAnalyzer】分析用户提示词意图...")
    prompt = _build_analyze_prompt(
        problem_statement, data_range_desc, output_desc, std_code, hint, problem_type
    )
    try:
        text = chat_text(ANALYZE_SYSTEM, prompt, temperature=0.2)
        obj = _extract_json_obj(text)
    except Exception as e:
        job_store.add_progress(job, f"【HintAnalyzer】LLM 分析失败，按 gen_strategy 兜底: {e}")
        return {
            "intent": "gen_strategy",
            "special_schemes": [],
            "gen_strategy_emphasis": hint,
            "constraint_notes": [],
            "construct_supported": True,
            "unsupported_reason": "",
        }

    intent = str(obj.get("intent") or "none").strip().lower()
    if intent not in {"special_construct", "gen_strategy", "constraint", "mixed", "none"}:
        intent = "gen_strategy"

    schemes = _extract_schemes(obj, hint) if intent in {"special_construct", "mixed"} else []
    emphasis = str(obj.get("gen_strategy_emphasis") or "").strip() if intent in {"gen_strategy", "mixed", "constraint"} else ""
    constraints = obj.get("constraint_notes") or [] if intent in {"constraint", "mixed"} else []
    if isinstance(constraints, str):
        constraints = [constraints]
    constraints = [str(x).strip() for x in constraints if str(x).strip()]

    # 兜底：若强调为空但意图含 strategy/constraint，把原提示词作为强调
    if intent in {"gen_strategy", "mixed", "constraint"} and not emphasis:
        emphasis = hint

    construct_supported = bool(obj.get("construct_supported", True))
    unsupported_reason = str(obj.get("unsupported_reason") or "").strip()
    if intent in {"special_construct", "mixed"} and not schemes:
        construct_supported = False
        if not unsupported_reason:
            unsupported_reason = "未能生成可执行的特殊构造方案（must_hold 为空或不可检验）"

    if schemes:
        ids = ", ".join(f"{s.get('id')}={s.get('construct_mode')}" for s in schemes)
        job_store.add_progress(
            job,
            f"【HintAnalyzer】intent={intent} | special schemes: {ids} | "
            f"supported={construct_supported}",
        )
    else:
        job_store.add_progress(
            job,
            f"【HintAnalyzer】intent={intent} | emphasis={len(emphasis)} 字 | "
            f"constraints={len(constraints)}",
        )

    return {
        "intent": intent,
        "special_schemes": schemes,
        "gen_strategy_emphasis": emphasis,
        "constraint_notes": constraints,
        "construct_supported": construct_supported,
        "unsupported_reason": unsupported_reason,
    }
