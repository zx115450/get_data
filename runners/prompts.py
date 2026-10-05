"""Agent task 构建器。"""
import json
import os
import re
from pathlib import Path

from server.text_agent import simplify_text, beautify_text
from utils.markup import to_plain_for_llm


# 计划篇幅改由 agent.prompts.stages 的每节行数上限控制，不再用总字数。


def _artifact_exe_name(base: str) -> str:
    """与 agent.tools.context._exe 对齐：Windows 带 .exe。"""
    return base + (".exe" if os.name == "nt" else "")


def missing_gen_validator_exes(job_dir: str | Path | None) -> list[str]:
    """返回 job 目录中缺失的 gen/validator 可执行文件名（已带平台后缀）。"""
    if not job_dir:
        return []
    d = Path(job_dir)
    if not d.is_dir():
        return [_artifact_exe_name("gen"), _artifact_exe_name("validator")]
    missing: list[str] = []
    for base in ("gen", "validator"):
        name = _artifact_exe_name(base)
        if not (d / name).exists():
            missing.append(name)
    return missing


def _brief_text(text: str, head: int, tail: int, label: str) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    if len(t) <= head + tail + 80:
        return t
    return t[:head] + f"\n\n...（{label}已截断）...\n\n" + t[-tail:]


def looks_like_unique_token_answer(
    stmt_plain: str = "",
    output_plain: str = "",
    std_for_prompt: str = "",
) -> bool:
    """启发式：唯一答案（按词/整数比对）→ 宜用内置 wcmp，少开自定义 SPJ。"""
    blob = "\n".join(
        [(stmt_plain or ""), (output_plain or ""), (std_for_prompt or "")[:2000]]
    )
    blob_l = blob.lower()
    if not blob.strip():
        return False
    # 多解/构造题：不自动 wcmp
    if any(
        h in blob
        for h in ("构造一组", "构造一个", "输出任意", "不唯一", "多解", "任意一组", "任意一个")
    ):
        return False
    if any(h in blob_l for h in ("special judge", "specialjudge")):
        # 题面显式 SPJ 语义时仍可能唯一；仅排除「构造/多解」已在上面
        pass
    unique_hints = (
        "输出一个整数", "输出一行一个整数", "答案唯一", "唯一答案",
        "最小总代价", "最小值", "最大值", "最优解对应唯一",
    )
    out_hints = ("一个整数", "一行一个整数", "单个整数", "输出整数")
    has_unique = any(h in blob for h in unique_hints) or any(
        h in (output_plain or "") for h in out_hints
    )
    if not has_unique:
        # 标程几乎只打一个数也算弱信号
        std = std_for_prompt or ""
        cout_n = len(re.findall(r"\bcout\s*<<", std))
        printf_n = len(re.findall(r"\bprintf\s*\(", std))
        if cout_n + printf_n == 0 or cout_n + printf_n > 4:
            return False
        # 仍需题面有「最小/最大/最优」之一，避免误伤
        if not any(h in blob for h in ("最小", "最大", "最优", "唯一")):
            return False
    return True


_BUILTIN_CHECKER_ALT = r"lcmp|wcmp|rcmp4|rcmp6|rcmp9|yesno"
# Markdown/引号包裹：`rcmp6` / 'wcmp' / "lcmp"
_BUILTIN_NAME_TOKEN = rf"[`'\"]*(?:{_BUILTIN_CHECKER_ALT})[`'\"]*"


def parse_builtin_checker_from_plan(plan_text: str) -> str | None:
    """从 checker_plan 解析「应使用内置 checker: wcmp」等。

    容忍 Markdown 反引号、中英文冒号、换行，以及「模板选型」与名称不在同一行。
    """
    text = plan_text or ""
    patterns = (
        # 应使用内置 checker: `rcmp6`
        rf"应使用内置\s*checker\s*[:：]\s*({_BUILTIN_NAME_TOKEN})",
        # 使用内置：wcmp / 使用内置 checker rcmp6
        rf"使用内置\s*(?:checker\s*)?[:：]?\s*({_BUILTIN_NAME_TOKEN})",
        # 内置 checker: lcmp
        rf"内置\s*checker\s*[:：]\s*({_BUILTIN_NAME_TOKEN})",
        # builtin checker: rcmp6 / builtin=wcmp
        rf"builtin\s*(?:checker\s*)?[:：=]\s*({_BUILTIN_NAME_TOKEN})",
    )
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if m:
            name = re.sub(r"[`'\"]+", "", m.group(1)).strip().lower()
            if name in ("lcmp", "wcmp", "rcmp4", "rcmp6", "rcmp9", "yesno"):
                return name

    # 后备：文中有「内置/无需自定义」信号，且 选型/模板 附近（可跨行）出现内置名
    if not re.search(
        r"无需自定义|使用内置|内置\s*checker|应使用内置|\bbuiltin\b",
        text,
        re.I,
    ):
        return None
    for name in ("lcmp", "wcmp", "rcmp4", "rcmp6", "rcmp9", "yesno"):
        # (?s) 让 . 跨行：## 2. 模板选型\n应使用内置 checker: `rcmp6`
        if re.search(
            rf"(?is)(?:模板|选型|builtin).{{0,80}}[`'\"]*\b{name}\b",
            text,
        ):
            return name
        if re.search(
            rf"(?is)(?:应使用内置|使用内置|内置\s*checker).{{0,60}}[`'\"]*\b{name}\b",
            text,
        ):
            return name
    return None


def build_checker_planner_user(
    stmt_plain: str,
    range_plain: str,
    output_plain: str,
    std_for_prompt: str,
    range_json: dict,
) -> str:
    """构造 Checker Planner 的 user prompt：只放题面、标程和范围材料。规则在系统提示里。"""
    parts = [
        "请按系统提示，为下面的材料写 checker 判定计划。\n",
        f"【题面】\n{(stmt_plain or '').strip()}",
    ]
    if (output_plain or "").strip():
        parts.append(f"\n【输出描述】\n{output_plain.strip()}")
    parts.append(f"\n【数据范围】\n{(range_plain or '').strip()}")
    parts.append(
        f"\n【range.json】\n```json\n{json.dumps(range_json, ensure_ascii=False, indent=2)}\n```"
    )
    if (std_for_prompt or "").strip():
        std_brief = _brief_text(std_for_prompt, 300, 200, "标程")
        parts.append(f"\n【标程】\n```\n{std_brief}\n```")
    return "\n".join(parts)


def build_checker_coder_task(
    stmt_plain: str,
    range_plain: str,
    output_plain: str,
    std_for_prompt: str,
    range_json: dict,
    failure_context: str = "",
    plan_text: str = "",
) -> str:
    """构造 Checker Coder task：只放计划、题面、标程和失败日志。规则在系统提示里。"""
    stmt_brief = _brief_text(stmt_plain, 800, 400, "题面")
    range_brief = _brief_text(range_plain, 300, 150, "范围")
    std_brief = _brief_text(std_for_prompt, 200, 150, "标程")
    out_brief = (output_plain or "").strip()
    if len(out_brief) > 600:
        out_brief = out_brief[:600] + "\n...（输出描述已截断）..."

    parts = ["请按系统提示，把计划实现为 checker.cpp。\n"]
    if (failure_context or "").strip():
        parts.append(f"【失败日志】\n{failure_context[:1000]}\n")
    if (plan_text or "").strip():
        parts.append(f"【计划】\n{plan_text.strip()}\n")
    if stmt_brief:
        parts.append(f"【题面】\n{stmt_brief}")
    if out_brief:
        parts.append(f"\n【输出描述】\n{out_brief}")
    if range_brief:
        parts.append(f"\n【数据范围】\n{range_brief}")
    parts.append(
        f"\n【range.json】\n```json\n{json.dumps(range_json, ensure_ascii=False, indent=2)}\n```"
    )
    if std_brief:
        parts.append(f"\n【标程】\n```\n{std_brief}\n```")
    return "\n".join(parts)


def build_checker_task(
    stmt_plain: str,
    range_plain: str,
    output_plain: str,
    std_for_prompt: str,
    range_json: dict,
    failure_context: str = "",
) -> str:
    """兼容旧名：等同 Checker Coder task。"""
    return build_checker_coder_task(
        stmt_plain, range_plain, output_plain, std_for_prompt, range_json,
        failure_context=failure_context,
    )


def build_reviewer_task(
    stmt_plain: str,
    range_plain: str,
    range_json: dict,
    gen_agent_summary: str,
) -> str:
    """为 Reviewer Agent 构造 task（精简版）。"""
    stmt_brief = (stmt_plain or "").strip()
    if len(stmt_brief) > 1200:
        stmt_brief = stmt_brief[:600] + "\n\n...（题面已截断）...\n\n" + stmt_brief[-400:]
    range_brief = (range_plain or "").strip()
    if len(range_brief) > 800:
        range_brief = range_brief[:400] + "\n...（范围已截断）...\n" + range_brief[-200:]
    parts = [
        "请按系统提示审查当前工作目录的 gen.cpp。",
        f"\n【题面摘要】\n{stmt_brief}",
        f"\n【数据范围摘要】\n{range_brief}",
        f"\n【range.json】\n```json\n{json.dumps(range_json, ensure_ascii=False, indent=2)}```",
        f"\n【Gen Agent 执行摘要】\n{gen_agent_summary[:500]}",
    ]
    return "\n".join(parts)


def build_fixer_task(
    stmt_plain: str,
    range_plain: str,
    range_json: dict,
    review_report: str,
    gen_agent_summary: str,
) -> str:
    """为 3.5 阶段 Fixer Agent 构造 task（精简版）。"""
    stmt_brief = (stmt_plain or "").strip()
    if len(stmt_brief) > 1200:
        stmt_brief = stmt_brief[:600] + "\n\n...（题面已截断）...\n\n" + stmt_brief[-400:]
    range_brief = (range_plain or "").strip()
    if len(range_brief) > 800:
        range_brief = range_brief[:400] + "\n...（范围已截断）...\n" + range_brief[-200:]

    # 只把 MUST_FIX 和 SHOULD_FIX 相关行带进来，避免报告太长
    report_lines = (review_report or "").splitlines()
    focused = [ln for ln in report_lines if any(k in ln for k in ("MUST_FIX", "MUST FIX", "SHOULD_FIX", "SHOULD FIX", "必须修", "建议修", "严重", "超时", "性能问题"))]
    focused_text = "\n".join(focused[:15]) if focused else (review_report or "")[:1000]

    parts = [
        "请按系统提示，根据审查报告修复。\n",
        f"【失败日志】\n{focused_text}\n",
        f"【题面】\n{stmt_brief}",
        f"\n【数据范围】\n{range_brief}",
        f"\n【range.json】\n```json\n{json.dumps(range_json, ensure_ascii=False, indent=2)}```",
        f"\n【前序摘要】\n{gen_agent_summary[:500]}",
    ]
    return "\n".join(parts)


def build_gen_fixer_task(
    stmt_plain: str,
    range_plain: str,
    range_json: dict,
    self_check_result: str,
    attempt: int,
    max_attempts: int,
    job_dir: str | Path | None = None,
    std_for_prompt: str = "",
    plan_text: str = "",
) -> str:
    """自检失败后的用户消息：失败日志、计划、题面、标程。规则在系统提示里。"""
    stmt_brief = (stmt_plain or "").strip()
    if len(stmt_brief) > 1200:
        stmt_brief = stmt_brief[:600] + "\n\n...（题面已截断）...\n\n" + stmt_brief[-400:]
    range_brief = (range_plain or "").strip()
    if len(range_brief) > 800:
        range_brief = range_brief[:400] + "\n...（范围已截断）...\n" + range_brief[-200:]
    error_log = _extract_failure_blocks(self_check_result, max_blocks=6, max_chars=1200)
    missing = missing_gen_validator_exes(job_dir)
    if missing:
        error_log = "缺失可执行文件：" + ", ".join(missing) + "。\n" + error_log
    std_brief = _brief_text(std_for_prompt, 400, 250, "标程")
    parts = [
        "请按系统提示，根据失败日志修复。\n",
        "【失败日志】\n" + error_log + "\n",
        "第 %d/%d 轮。\n" % (attempt, max_attempts),
    ]
    if (plan_text or "").strip():
        parts.append("【计划】\n" + plan_text.strip() + "\n")
    parts.append("【题面】\n" + stmt_brief)
    if range_brief:
        parts.append("\n【数据范围】\n" + range_brief)
    parts.append(
        "\n【range.json】\n```json\n"
        + json.dumps(range_json, ensure_ascii=False, indent=2)
        + "```"
    )
    if std_brief:
        parts.append("\n【标程】\n```\n" + std_brief + "\n```")
    return "\n".join(parts)


def build_coder_rewrite_task(
    stmt_plain: str,
    range_plain: str,
    range_json: dict,
    self_check_result: str,
    gen_agent_summary: str,
    std_for_prompt: str = "",
    plan_text: str = "",
) -> str:
    """骨架重写的用户消息：失败日志、计划、题面、标程。规则在系统提示里。"""
    stmt_brief = (stmt_plain or "").strip()
    if len(stmt_brief) > 1200:
        stmt_brief = stmt_brief[:600] + "\n\n...（题面已截断）...\n\n" + stmt_brief[-400:]
    range_brief = (range_plain or "").strip()
    if len(range_brief) > 800:
        range_brief = range_brief[:400] + "\n...（范围已截断）...\n" + range_brief[-200:]
    error_log = _extract_failure_blocks(self_check_result, max_blocks=8, max_chars=1500)
    std_brief = _brief_text(std_for_prompt, 400, 250, "标程")
    parts = [
        "请按系统提示，根据失败日志整份重写。\n",
        "【失败日志】\n" + error_log + "\n",
    ]
    if (gen_agent_summary or "").strip():
        parts.append("【前序摘要】\n" + gen_agent_summary[:500] + "\n")
    if (plan_text or "").strip():
        parts.append("【计划】\n" + plan_text.strip() + "\n")
    parts.append("【题面】\n" + stmt_brief)
    if range_brief:
        parts.append("\n【数据范围】\n" + range_brief)
    parts.append(
        "\n【range.json】\n```json\n"
        + json.dumps(range_json, ensure_ascii=False, indent=2)
        + "```"
    )
    if std_brief:
        parts.append("\n【标程】\n```\n" + std_brief + "\n```")
    return "\n".join(parts)


def _extract_failure_blocks(text: str, max_blocks: int = 6, max_chars: int = 1200) -> str:
    """从自检/批量失败日志中提取前 N 个 FAIL/ERROR 块，用于 Fixer 锚定。"""
    if not text:
        return ""
    lines = text.splitlines()
    blocks = []
    current = []
    for line in lines:
        if any(k in line for k in ("FAIL", "ERROR", "MUST_FIX", "GIVE UP", "TIMEOUT", "MEMORY")):
            if current:
                blocks.append("\n".join(current))
            current = [line]
        elif current:
            current.append(line)
    if current:
        blocks.append("\n".join(current))
    if not blocks:
        return text[:max_chars] + (f"\n...[{len(text)} chars truncated]..." if len(text) > max_chars else "")
    chosen = blocks[:max_blocks]
    result = "\n\n".join(chosen)
    if len(result) > max_chars:
        result = result[:max_chars] + f"\n...[{len(result)} chars truncated]..."
    return result


def build_batch_fixer_task(
    stmt_plain: str,
    range_plain: str,
    range_json: dict,
    failures: list[dict],
    attempt: int,
    max_attempts: int,
    special_only: bool = False,
) -> str:
    """为批量生成失败后的修复 Agent 构造 task（精简版）。"""
    stmt_brief = (stmt_plain or "").strip()
    if len(stmt_brief) > 1200:
        stmt_brief = stmt_brief[:600] + "\n\n...（题面已截断）...\n\n" + stmt_brief[-400:]

    range_brief = (range_plain or "").strip()
    if len(range_brief) > 800:
        range_brief = range_brief[:400] + "\n...（范围已截断）...\n" + range_brief[-200:]

    # 按类型聚合，只保留 Top 5 样例
    by_type: dict[str, list[dict]] = {}
    for f in failures:
        by_type.setdefault(f.get("planned_type", "unknown"), []).append(f)

    summary_lines = []
    for typ, fs in sorted(by_type.items()):
        summary_lines.append(f"- type={typ}: {len(fs)} 组失败")
        for f in fs[:2]:  # 每类型只展示 2 个代表
            err = (f.get("error") or "").replace("\n", " ")
            summary_lines.append(f"  * #{f.get('index')}: {err[:120]}")

    sample_blocks = []
    for f in failures[:5]:
        preview = f.get("input_preview") or ""
        if preview:
            sample_blocks.append(
                f"# 组号 {f.get('index')} (type={f.get('planned_type')})\n"
                f"```\n{preview[:300]}\n```"
            )
    sample_block = "\n\n".join(sample_blocks)

    if special_only:
        parts = [
            "【失败日志】特殊样例批量生成失败。",
            f"\n这是第 {attempt}/{max_attempts} 轮自动修复；若本轮仍失败，将保留成功测例并中止任务。",
            f"\n【题面摘要】\n{stmt_brief}",
            f"\n【数据范围摘要】\n{range_brief}",
            f"\n【range.json】\n```json\n{json.dumps(range_json, ensure_ascii=False, indent=2)}```",
            f"\n【失败统计】\n共 {len(failures)} 组失败\n" + "\n".join(summary_lines),
        ]
        if sample_block:
            parts.append(
                "\n【失败样例输入预览】\n"
                f"{sample_block}\n"
            )
        parts.insert(0, "请按系统提示，根据失败日志修复。\n")
        return "\n".join(parts)

    parts = [
        "【失败日志】批量生成失败。",
        f"\n这是第 {attempt}/{max_attempts} 轮自动修复；若本轮仍失败，将保留成功测例并中止任务。",
        f"\n【题面摘要】\n{stmt_brief}",
        f"\n【数据范围摘要】\n{range_brief}",
        f"\n【range.json】\n```json\n{json.dumps(range_json, ensure_ascii=False, indent=2)}```",
        f"\n【失败统计】\n共 {len(failures)} 组失败\n" + "\n".join(summary_lines),
    ]
    if sample_block:
        parts.append(
            "\n【失败样例输入预览（供定位根因）】\n"
            f"{sample_block}\n"
            "每段预览已截断到 300 字符；完整数据范围以 range.json 为准。"
        )
    parts.insert(0, "请按系统提示，根据失败日志修复。\n")
    return "\n".join(parts)


def prepare_plain_texts(problem_statement: str, data_range_desc: str) -> tuple[str, str, str, str, str]:
    """返回 (stmt_plain, range_plain, output_plain, raw_stmt_for_prompt, raw_range_for_prompt)。"""
    stmt_plain = problem_statement
    try:
        stmt_plain = simplify_text(problem_statement or "", kind="statement")
    except Exception:
        stmt_plain = to_plain_for_llm(problem_statement or "")

    range_plain = to_plain_for_llm(data_range_desc or "")
    output_plain = to_plain_for_llm("")  # 占位；由调用方填充

    raw_stmt = problem_statement or ""
    raw_range = data_range_desc or ""
    if len(raw_stmt) > 6000:
        raw_stmt = raw_stmt[:3000] + "\n\n...（原始题面过长，中间省略）...\n\n" + raw_stmt[-2000:]
    if len(raw_range) > 3000:
        raw_range = raw_range[:1500] + "\n\n...（原始范围描述过长，中间省略）...\n\n" + raw_range[-1000:]
    return stmt_plain, range_plain, output_plain, raw_stmt, raw_range


def build_std_block(std_code: str, lang: str) -> str:
    """构造喂给 Agent 的标程片段 block。"""
    std_for_prompt = std_code
    if len(std_for_prompt) > 12000:
        std_for_prompt = (
            std_code[:6000]
            + f"\n\n/* ... std 共 {len(std_code)} 字符，中间已省略；完整标程已编译，可用 run_std 实测 ... */\n\n"
            + std_code[-4000:]
        )
    return f"\n\n【标程】\n```\n{std_for_prompt}\n```\n"
