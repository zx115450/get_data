"""Agent 主循环：消息 + 工具 + 循环。

支持按阶段切换 System Prompt（stage_prompts）：例如先让 Agent 只写 range.json，
写完后自动切换为 gen/validator 阶段的完整 prompt，避免一个巨型 system 从头用到尾。

支持 write_check_discipline：成功 write_gen/write_validate 后自动跑快速自检，
禁止未自检连续改写。

支持 checker_write_discipline：成功 write_checker 后自动 run_checker_self_check，
每步最多一次 write_checker，自检通过后禁止再写。
"""
import concurrent.futures
import json
from functools import wraps

from . import call_chain, llm, prompts, tools
from . import trace as agent_trace
from .budget import CodingBudgetExceeded, consume_coding_call
from .tools.context import _exe
from .tools.run import RawToolOutput
from .tools.schema import _invoke_text_tool
from .tools.write import delegated_writer

# 默认完整版：兼容旧代码，仍可用 system_prompt 覆盖。
SYSTEM_PROMPT = prompts.default_full_prompt

# 写代码类工具：门禁针对这些（不含 write_range）
_WRITE_CODE_TOOLS = frozenset({
    "write_gen", "write_special_gen", "write_special_check",
    "write_validate", "write_file",
})

_CHECKER_WRITE_TOOLS = frozenset({"write_checker", "use_builtin_checker", "use_checker_template"})
_KNOWN_TOOLS = frozenset(tools.FUNCTIONS)
_MUTATING_TOOLS = _WRITE_CODE_TOOLS | _CHECKER_WRITE_TOOLS | {"write_range", "run_self_check", "run_checker_self_check"}


# 阶段切换提示词
_STAGE_SWITCH = {
    "range_to_gen": "【阶段切换】range 已规划完成，现在进入 gen/validator 阶段。请按新的 system 规则写 C++ 生成器/校验器，并完成自检。",
    "gen_to_check": "【阶段切换】gen/validator 已就绪，现在进入强化自检阶段。请调用 run_self_check()，通过后调 finish。",
}


def _switch_stage(
    messages: list,
    current_stage: str,
    target_stage: str,
    stage_prompts: dict[str, str],
    *,
    stage_tool_schemas: dict[str, list] | None = None,
    current_schemas: list | None = None,
    verbose: bool = True,
    step: int = 0,
) -> tuple[str, list]:
    """替换 messages[0] 的 system prompt，并追加阶段切换提示。

    若提供了 stage_tool_schemas，会同步切换当前可用工具列表。
    返回 (new_stage, new_schemas)。
    """
    new_prompt = stage_prompts.get(target_stage)
    if not new_prompt or target_stage == current_stage:
        return current_stage, current_schemas or []

    messages[0]["content"] = new_prompt
    switch_msg = _STAGE_SWITCH.get(f"{current_stage}_to_{target_stage}",
                                   f"【阶段切换】进入 {target_stage} 阶段，请按新的 system 规则继续。")
    messages.append({"role": "user", "content": switch_msg})
    if verbose:
        print(f"[step {step}] stage switch: {current_stage} -> {target_stage}")

    new_schemas = current_schemas
    if stage_tool_schemas is not None and target_stage in stage_tool_schemas:
        new_schemas = stage_tool_schemas[target_stage]
    return target_stage, new_schemas or []


def _filter_schemas(schemas: list, deny_names: set[str] | frozenset[str]) -> list:
    """从 tool schemas 中去掉指定工具。"""
    out = []
    for s in schemas:
        name = (s.get("function") or {}).get("name", "")
        if name not in deny_names:
            out.append(s)
    return out


def _schema_tool_names(schemas: list | None) -> set[str]:
    names: set[str] = set()
    for s in schemas or []:
        name = (s.get("function") or {}).get("name", "")
        if name:
            names.add(name)
    return names


def _is_range_only_schemas(schemas: list | None) -> bool:
    """当前可用工具是否仅为 write_range + finish（range-only 阶段）。"""
    names = _schema_tool_names(schemas)
    return "write_range" in names and names <= {"write_range", "finish"}


def is_failure_summary(summary: object) -> bool:
    if not isinstance(summary, str):
        return False
    text = summary.strip()
    return any(text.startswith(prefix) and text[len(prefix):].strip()
               for prefix in ("失败：", "失败:", "ERROR:"))


def _valid_range_on_disk() -> bool:
    from pipeline.gen_data import validate_range_json

    try:
        data = json.loads((tools._wd() / "range.json").read_text(encoding="utf-8"))
        return not validate_range_json(data)
    except (OSError, ValueError, RecursionError):
        return False


def _norm_read_path(path: str) -> str:
    """归一化 read_file 路径，用于去重（相对路径、统一斜杠与大小写）。"""
    p = (path or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lower()


def _preview(result: str, limit: int = 120) -> str:
    """进度预览：编译失败时保留完整首条 error 行，避免截成 error: cal…。"""
    text = result or ""
    if text.startswith("ERROR:") and ("编译失败" in text or "compile" in text.lower()):
        lines = text.splitlines()
        head: list[str] = []
        err_line = ""
        for ln in lines:
            head.append(ln)
            if (not err_line) and ("error:" in ln.lower()):
                err_line = ln.strip()
                break
            if len("\n".join(head)) > 280:
                break
        preview = "\n".join(head)
        if err_line and err_line not in preview:
            preview = preview + "\n" + err_line
        if len(preview) <= 600:
            return preview
        # 仍过长：前缀 + 完整 error 行
        prefix = preview[:400].rstrip()
        if err_line:
            return f"{prefix}\n...\n{err_line}"
        return prefix + "..."
    return text if len(text) <= limit else text[:limit] + "..."


def _truncate_for_messages(name: str, result: str) -> str:
    """把工具结果压到适合塞回 LLM 上下文的长度。"""
    if name == "run_gen" and len(result) > 2000 and not result.startswith("ERROR"):
        lines = result.splitlines()
        first_line = lines[0] if lines else ""
        last_line = lines[-1] if lines else ""
        return (
            f"[run_gen] generated {len(result)} chars, {len(lines)} lines. "
            f"first line: {first_line[:80]}... last line: {last_line[:80]}..."
        )
    if name == "run_validate" and len(result) > 1200 and result.startswith("OK"):
        return "OK: valid"
    if name == "run_std" and len(result) > 1200 and not result.startswith("ERROR"):
        lines = result.splitlines()
        return (
            f"[run_std] produced {len(result)} chars, {len(lines)} lines. "
            f"first line: {lines[0][:80]}... last line: {lines[-1][:80]}..."
        )
    if name == "run_self_check" and len(result) > 3000:
        if result.startswith("OK"):
            return "OK: self_check passed (details truncated)"
        return result[:2500] + f"\n...[{len(result)} chars truncated]...\n" + result[-500:]
    if len(result) > 4000:
        return result[:2000] + f"\n...[{len(result)} chars truncated]...\n" + result[-800:]
    return result


def _traced_run(implementation):
    @wraps(implementation)
    def traced(*args, **kwargs):
        with call_chain.span("agent.run") as operation:
            summary = implementation(*args, **kwargs)
            if is_failure_summary(summary) or summary.startswith("预算用尽"):
                operation.set_status_error()
            return summary
    return traced


def _tool_failed(result: str) -> bool:
    return not isinstance(result, RawToolOutput) and result.startswith(("ERROR", "FAIL", "checker TIMEOUT"))


def _call_tool(name, args, step, *, function=None, automatic=False):
    tool = name if name in _KNOWN_TOOLS else "other"
    with call_chain.span("agent.tool", tool=tool, step=step, auto=automatic) as operation:
        agent_trace.audit_tool("started", tool, step, arguments=args, automatic=automatic)
        try:
            result = _invoke_text_tool(name, function, args) if function is not None else tools.dispatch(name, args)
            if name == "write_range" and result.startswith("OK") and not _valid_range_on_disk():
                result = "ERROR: range.json 校验失败：磁盘上没有可通过结构校验的方案。"
        except BaseException:
            agent_trace.audit_tool("finished", tool, step, status="interrupted", automatic=automatic)
            raise
        failed = _tool_failed(result)
        agent_trace.audit_tool("finished", tool, step, result=result, status="error" if failed else "ok", automatic=automatic)
        if failed:
            operation.set_status_error()
        return result, call_chain.current_ids()


@_traced_run
def run(
    task: str,
    max_steps: int = 30,
    verbose: bool = True,
    system_prompt: str | None = None,
    stage_prompts: dict[str, str] | None = None,
    stage_tool_schemas: dict[str, list] | None = None,
    on_event=None,
    tool_schemas=None,
    write_check_discipline: bool = False,
    checker_write_discipline: bool = False,
    self_check_fast: bool = False,
    self_check_args: dict | None = None,
    tool_limits: dict[str, int] | None = None,
) -> str:
    """跑一轮 Agent。

    task:           给 Agent 的任务描述
    max_steps:      最多循环多少轮，防止空转
    verbose:        是否打印每步动作
    system_prompt:  单阶段系统提示词；与 stage_prompts 二选一，默认用 prompts.default_full_prompt
    stage_prompts:  阶段化 system 字典，如 {"range": "...", "gen": "...", "check": "..."}
                    Agent 在调用 write_range 后自动切到 gen 阶段的 prompt；
                    在 run_self_check 之后可切到 check 阶段的 prompt（若提供）。
    stage_tool_schemas: 阶段化工具列表，与 stage_prompts 的键对齐；
                    切换阶段时同步换可用工具，例如 gen 阶段不暴露 write_checker。
    on_event:       可选回调 on_event(step, name, args, preview)，用于外部追踪进度
    tool_schemas:   可选，覆盖默认 TOOL_SCHEMAS（例如只允许 write_range）；
                    若同时用 stage_tool_schemas，base_schemas 默认不会被使用。
    write_check_discipline:
                    True 时启用「写一次 → 自动快速自检」硬门禁：
                    - 同一步可并行 write_gen + write_validate（算一次 fix）
                    - 写入成功且本步未自检 → 先 ensure_self_check_prereqs
                      （缺 exe 时尝试用磁盘 .cpp 重编译；本步刚编译失败的项跳过重编；仍缺则提示修复，不跑自检）
                    - 双产物就绪后系统自动 run_self_check(fast)
                    - 自检通过后禁止再 write_*，只能 finish / 只读工具
                    - 自检失败后允许再写一轮，写完再次自动自检
    checker_write_discipline:
                    True 时启用 checker「写一次 → 自动自检」：
                    - 每步最多一次 write_checker
                    - 写入并编译成功且本步未自检 → 自动 run_checker_self_check
                    - 编译失败不计入 tool_limits 中的 write_checker 次数
                    - 自检通过后禁止再 write_checker，只能 finish
    self_check_fast:
                    True 时 Agent 主动调用的 run_self_check 强制 fast_mode=True
                    （与门禁的自动自检一致；完整自检由外层 runner 负责）。
    self_check_args:
                    额外传给 run_self_check / ensure_self_check_prereqs 的参数，
                    如 {"skip_special": True} 或 {"special_only": True}。
    tool_limits:      限制单个工具最多被调用次数，例如 {"write_special_check": 3}。
                      超过限制时该工具返回 ERROR，并提示模型改用其他工具或 finish。
    返回:           finish 的 summary，或 "预算用尽"
    """
    _sc_args = dict(self_check_args or {})
    manual_check_args = dict(_sc_args)
    if self_check_fast or write_check_discipline:
        manual_check_args["fast_mode"] = True
    if system_prompt is None and stage_prompts is None:
        system_prompt = SYSTEM_PROMPT

    base_schemas = tool_schemas if tool_schemas is not None else tools.TOOL_SCHEMAS
    schemas = base_schemas

    # 初始化阶段
    if stage_prompts is not None:
        initial_stage = "range" if "range" in stage_prompts else "gen"
        current_system = stage_prompts.get(
            initial_stage,
            stage_prompts.get("gen", system_prompt or SYSTEM_PROMPT),
        )
        current_stage = initial_stage
        if stage_tool_schemas is not None and initial_stage in stage_tool_schemas:
            schemas = stage_tool_schemas[initial_stage]
    else:
        current_system = system_prompt or SYSTEM_PROMPT
        current_stage = "single"

    messages = [
        {"role": "system", "content": current_system},
        {"role": "user", "content": task},
    ]

    # 工具调用次数限制
    tool_counts: dict[str, int] = {name: 0 for name in (tool_limits or {})}

    # LLM 偶尔会只返回文本不调工具（如「解释一下思路」）。此时不直接 finish，
    # 而是发一条 nudge 提醒它调工具。连续 nudge 太多次仍不改，才放弃。
    max_nudges = 3
    nudge_count = 0

    # 门禁状态：快速自检是否已通过（通过后禁止再写）
    check_ok = False
    checker_check_ok = False
    # 同一 Agent 轮次内已成功读过的路径，禁止重复 read_file（如两次 gen_plan.md）
    read_paths_ok: set[str] = set()
    executed_requests: set[tuple[str, str]] = set()

    for step in range(1, max_steps + 1):
        range_only = _is_range_only_schemas(schemas)
        switch_after_range = current_stage == "range" and bool((stage_prompts or {}).get("gen"))
        # 自检通过后从 schema 里拿掉写代码工具，减少模型违规调用
        step_schemas = schemas
        if write_check_discipline and check_ok:
            step_schemas = _filter_schemas(schemas, _WRITE_CODE_TOOLS)
        if checker_write_discipline and checker_check_ok:
            step_schemas = _filter_schemas(step_schemas, _CHECKER_WRITE_TOOLS)
        allowed = _schema_tool_names(step_schemas)

        try:
            consume_coding_call()
            with call_chain.span("agent.model", step=step) as model_call:
                actions = llm.chat(messages, step_schemas)
                model_call.set_attribute("tool_calls", len(actions))
        except (llm.TokenBudgetExceeded, CodingBudgetExceeded) as e:
            if verbose:
                print(f"[step {step}] token budget exceeded: {e}")
            if on_event:
                on_event(step, "budget", {"reason": str(e)}, str(e)[:120])
            agent_trace.log_event(
                step=step, tool="budget", result=str(e), args_size=0,
            )
            kind = "calls" if isinstance(e, CodingBudgetExceeded) else "token"
            return f"预算用尽（{kind}）：{e}"

        # LLM 没调任何工具：发 nudge 提醒它调工具，而不是直接 finish。
        # 这避免了「LLM 解释思路 → Agent 立刻终止 → 没产出 gen」的常见失败模式。
        if not actions:
            nudge_count += 1
            if nudge_count > max_nudges:
                if verbose:
                    print(f"[step {step}] LLM 连续 {max_nudges} 次不调工具，放弃")
                if on_event:
                    on_event(step, "give_up", {"reason": "LLM 连续多次不调工具"}, "")
                agent_trace.log_event(
                    step=step, tool="give_up", result="LLM 连续多次不调工具",
                )
                return "预算用尽（LLM 连续多次不调工具）"
            if write_check_discipline and check_ok:
                nudge_msg = (
                    "快速自检已通过。请立即调用 finish(summary) 结束，"
                    "不要再改写 gen/validator，也不要只输出文字。"
                )
            else:
                names = "、".join(sorted(allowed)) or "无"
                nudge_msg = f"上一条回复没有调用工具。本轮开放的工具为 {names}，请按当前阶段要求继续。"
                if "finish" in allowed:
                    nudge_msg += "需要结束时请单独调用 finish。"
            messages.append({"role": "user", "content": nudge_msg})
            if verbose:
                print(f"[step {step}] nudge #{nudge_count}（LLM 没调工具）")
            if on_event:
                on_event(step, "nudge", {"count": nudge_count}, nudge_msg[:120])
            agent_trace.log_event(
                step=step, tool="nudge", result=nudge_msg[:80],
                extra={"count": nudge_count},
            )
            continue

        # LLM 调了工具，重置 nudge 计数
        nudge_count = 0

        rejected = [None] * len(actions)
        fingerprints = [None] * len(actions)
        effective_args = [None] * len(actions)
        replay = [False] * len(actions)
        for idx, act in enumerate(actions):
            if not isinstance(act.args, dict) or act.args.get("_args_parse_failed"):
                rejected[idx] = "ERROR: 工具参数未能完整解析为 JSON 对象，本次未执行；请重新提交完整参数。"
            elif act.name not in allowed:
                rejected[idx] = f"ERROR: 本轮未开放工具 {act.name}，禁止调用。请使用当前工具列表。"
            else:
                clean, rejected[idx] = tools.validate_tool_args(act.name, act.args)
                if rejected[idx] is not None:
                    continue
                if act.name == "write_file":
                    try:
                        writer = delegated_writer(clean["path"])
                    except (OSError, ValueError, RuntimeError):
                        rejected[idx] = "ERROR: 只能写入当前工作目录内的普通文件。"
                        continue
                    if writer:
                        if writer not in allowed or tool_limits and "write_file" in tool_limits:
                            rejected[idx] = "ERROR: 该文件需使用本阶段开放的专用写入工具。"
                            continue
                        # Charge the actual writer and apply its stage gates and replay checks.
                        act = llm.Action(writer, {"content": clean["content"]}, act.tool_call_id)
                        actions[idx] = act
                        clean = act.args
                effective_args[idx] = manual_check_args if act.name == "run_self_check" else clean
                if act.name in _MUTATING_TOOLS:
                    fingerprint, _ = agent_trace.tool_input_digest(act.name, effective_args[idx])
                    fingerprints[idx] = fingerprint
                    if act.tool_call_id and (act.tool_call_id, fingerprint) in executed_requests:
                        replay[idx] = True
                        rejected[idx] = "ERROR: 此调用已经执行，请根据原工具结果决定下一步。"

        # Cold builds have separate outputs. During repairs the writer removes its old
        # executable; its peer must not observe that temporary state in the idle gate.
        pair = {"write_gen", "write_validate"}
        results = [None] * len(actions)
        tool_ids = [None] * len(actions)
        if (len(actions) == 2 and {act.name for act in actions} == pair
                and not any(rejected) and not pair.intersection(tool_limits or {})
                and not any((tools._wd() / _exe(name)).is_file() for name in ("gen", "validator"))):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(call_chain.capture(_call_tool), act.name, effective_args[idx], step)
                           for idx, act in enumerate(actions)]
                for idx, future in enumerate(futures):
                    results[idx], tool_ids[idx] = future.result()
        writes_seen = set()
        dispatched_this_step = set()

        range_written_ok = False
        had_successful_write = False
        had_self_check = False
        had_successful_checker_write = False
        checker_write_charged = False
        had_checker_self_check = False
        # 本步 write_gen / write_validate 已失败时，precheck 禁止用同一份坏源码重编
        skip_recompile: set[str] = set()

        for idx, act in enumerate(actions):
            error = rejected[idx]
            if error is None and write_check_discipline and check_ok and act.name in _WRITE_CODE_TOOLS:
                error = "ERROR: 快速自检已通过，禁止继续改写。请单独调用 finish。"
            if error is None and checker_write_discipline and checker_check_ok and act.name in _CHECKER_WRITE_TOOLS:
                error = "ERROR: checker 自检已通过，禁止继续改写或安装 checker。请单独调用 finish。"
            if error is None and (act.name == "write_range" and range_only
                                  or act.name == "write_checker" and checker_write_discipline):
                if act.name in writes_seen:
                    error = f"ERROR: 本步已有一次 {act.name}，禁止同轮连写。请查看工具结果后再决定。"
                writes_seen.add(act.name)
            fingerprint = fingerprints[idx]
            if fingerprint is not None and fingerprint in dispatched_this_step:
                replay[idx] = True
                if error is None:
                    error = "ERROR: 同一步重复提交了相同调用，已经执行一次。"
            if error is None and tool_limits and act.name in tool_limits:
                limit = tool_limits[act.name]
                if tool_counts[act.name] >= limit:
                    error = f"ERROR: {act.name} 已达调用次数限制（{limit}），本次未执行。"
                else:
                    tool_counts[act.name] += 1

            if verbose:
                print(f"[step {step}] {act.name} (args_size={agent_trace.args_size(act.args)})")

            if error is None and fingerprint is not None:
                dispatched_this_step.add(fingerprint)
                if act.tool_call_id:
                    executed_requests.add((act.tool_call_id, fingerprint))

            if error is None and act.name == "finish":
                summary = act.args.get("summary", "done")
                failure = is_failure_summary(summary)
                reuse_range = not failure and switch_after_range
                if len(actions) != 1:
                    error = "ERROR: finish 必须单独调用，请先查看本轮其他工具的结果。"
                elif not isinstance(summary, str):
                    error = "ERROR: finish 的 summary 必须是字符串。"
                elif not failure and (range_only or current_stage == "range") and not _valid_range_on_disk():
                    error = "ERROR: 缺少有效的 range.json，请先调用 write_range 写出合法方案。"
                elif not failure and not reuse_range and ((write_check_discipline and not check_ok)
                                                          or (checker_write_discipline and not checker_check_ok)):
                    check_name = "run_self_check" if write_check_discipline and not check_ok else "run_checker_self_check"
                    error = f"ERROR: 尚未通过 {check_name}，请先完成自检；无法继续时用「失败：具体原因」结束。"
                else:
                    result = "OK: 已复用 range.json，继续下一阶段。" if reuse_range else summary
                    with call_chain.span("agent.tool", tool="finish", step=step, auto=False) as finish:
                        agent_trace.audit_tool("started", "finish", step, arguments=effective_args[idx])
                        if failure:
                            finish.set_status_error()
                        agent_trace.audit_tool("finished", "finish", step, status="error" if failure else "ok", result=result)
                        tool_ids[idx] = call_chain.current_ids()
                    if reuse_range:
                        range_written_ok = True
                        results[idx] = result
                    else:
                        if verbose:
                            print(f"[done] {summary}")
                        agent_trace.log_event(step=step, tool="finish", result="ERROR: " + summary if failure else "OK",
                                              args_size=agent_trace.args_size(act.args), extra=tool_ids[idx],
                                              outcome="error" if failure else "ok")
                        return summary

            result = error if error is not None else results[idx]
            if result is None:
                if act.name == "run_self_check":
                    # The public tool has no model-controlled scope or tier options.
                    args = effective_args[idx]
                    result, tool_ids[idx] = _call_tool(act.name, args, step, function=tools.run_self_check if args else None)
                elif act.name == "read_file":
                    path = str((act.args or {}).get("path") or "")
                    key = _norm_read_path(path)
                    if key and key in read_paths_ok:
                        result = (
                            f"ERROR: 本阶段已读过 {path}，内容已在上文工具结果中。"
                            "禁止重复 read_file。请直接 write_gen / write_validate / finish。"
                        )
                        error = result
                    else:
                        result, tool_ids[idx] = _call_tool(act.name, effective_args[idx], step)
                else:
                    result, tool_ids[idx] = _call_tool(act.name, effective_args[idx], step)
            if error is not None:
                tool = act.name if act.name in _KNOWN_TOOLS else "other"
                with call_chain.span("agent.tool_rejected", tool=tool, step=step) as rejected_call:
                    rejected_call.set_status_error()
                    tool_ids[idx] = call_chain.current_ids()
                    agent_trace.audit_tool("rejected", tool, step, arguments=effective_args[idx], result=error,
                                           status="duplicate" if replay[idx] else "denied")
            results[idx] = result

            result_for_llm = _truncate_for_messages(act.name, result)

            if verbose:
                print(f"        -> {_preview(result)}")
            if on_event:
                on_event(step, act.name, dict(act.args) if isinstance(act.args, dict) else {}, _preview(result))
            agent_trace.log_event(
                step=step,
                tool=act.name if act.name in _KNOWN_TOOLS else "other",
                result=result,
                outcome="rejected" if error else "error" if _tool_failed(result) else "ok",
                args_size=agent_trace.args_size(act.args),
                extra=tool_ids[idx],
            )

            # 把工具结果作为 tool 消息塞回上下文
            # 必须带 tool_call_id，对应 assistant 的 tool_calls
            messages.append({
                "role": "tool",
                "tool_call_id": act.tool_call_id,
                "content": result_for_llm,
            })
            if error is not None:
                continue  # Rejected calls neither consume a write nor change verification state.

            # 同一步并行多次读同一文件：第一次成功后登记，后续拒掉
            if act.name == "read_file" and not _tool_failed(result):
                key = _norm_read_path(str((act.args or {}).get("path") or ""))
                if key:
                    read_paths_ok.add(key)

            if act.name == "write_range" and str(result).startswith("OK"):
                range_written_ok = True

            if act.name in _WRITE_CODE_TOOLS and isinstance(result, str) and result.startswith("OK"):
                had_successful_write = True
                had_self_check = False  # A preceding check did not cover this write.
            elif act.name in {"write_checker", "use_builtin_checker"} and isinstance(result, str) and result.startswith("OK"):
                had_successful_checker_write = True
                had_checker_self_check = False
                checker_write_charged = act.name == "write_checker"
            elif act.name == "use_checker_template" and isinstance(result, str) and result.startswith("OK"):
                # A template is a placeholder and needs a subsequent successful write.
                had_successful_checker_write = False
            elif act.name == "write_checker" and isinstance(result, str) and result.startswith("ERROR"):
                # 编译失败 / 摘要拒写：不计入 write_checker 成功额度，便于修编译
                if tool_limits and "write_checker" in tool_counts:
                    tool_counts["write_checker"] = max(
                        0, tool_counts.get("write_checker", 1) - 1
                    )
            elif act.name == "write_range" and isinstance(result, str) and result.startswith("ERROR"):
                # 缺 content / JSON 非法 / 校验失败：不占额度，下一轮可再写
                if tool_limits and "write_range" in tool_counts:
                    tool_counts["write_range"] = max(
                        0, tool_counts.get("write_range", 1) - 1
                    )
            elif act.name == "write_gen" and isinstance(result, str) and result.startswith("ERROR"):
                skip_recompile.add("gen")
            elif act.name == "write_special_gen" and isinstance(result, str) and result.startswith("ERROR"):
                skip_recompile.add("gen_special")
            elif act.name == "write_special_check" and isinstance(result, str) and result.startswith("ERROR"):
                skip_recompile.add("check_special")
            elif act.name == "write_validate" and isinstance(result, str) and result.startswith("ERROR"):
                skip_recompile.add("validator")

            if act.name == "run_self_check":
                had_self_check = True
                if isinstance(result, str) and result.startswith("OK"):
                    check_ok = True
                else:
                    check_ok = False

            if act.name == "run_checker_self_check":
                had_checker_self_check = True
                if isinstance(result, str) and result.startswith("OK"):
                    checker_check_ok = True
                else:
                    checker_check_ok = False

        # range-only：本步 write_range 已成功 → 立即结束，杜绝反复改写空转
        if range_only and range_written_ok and not switch_after_range:
            if verbose:
                print(f"[step {step}] write_range OK; auto-finish (range-only)")
            if on_event:
                on_event(
                    step, "finish",
                    {"auto": True, "reason": "write_range_ok"},
                    "已写出 range.json",
                )
            return "已写出 range.json（write_range 成功后自动结束）"

        # write_* 缺 content / 参数截断 / 截断恢复：立刻强提醒，避免空转
        failed_content_tools = list(dict.fromkeys(
            act.name
            for i, act in enumerate(actions)
            if act.name in allowed and act.name in _WRITE_CODE_TOOLS | {"write_checker", "write_range"}
            and isinstance(results[i], str)
            and results[i].startswith("ERROR")
            and any(marker in results[i] for marker in (
                "缺少必填参数 content", "参数不完整", "参数疑似截断",
                "JSON 解析失败", "不是合法 JSON", "range.json 校验失败",
                "来自截断 JSON 恢复", "未能完整解析为 JSON 对象",
            ))
        ))
        if failed_content_tools:
            if "write_range" in failed_content_tools:
                follow = (
                    "【硬错误 · write_range 失败】content 必须是完整合法 range.json。"
                    "下一轮再调用一次 write_range（arguments 只能是 "
                    '{"content":"{\\"count\\":15,\\"constraints\\":...,\\"edge_cases\\":[...]}"}'
                    "）；禁止空调用、禁止同轮连写。"
                    "校验失败则按 ERROR 逐条改完再写。无已有 range 时禁止 finish「无需重写」。"
                )
            else:
                retry_tool = failed_content_tools[0]
                follow = (
                    f"【硬错误 · content 不完整】上一轮 {retry_tool} 的参数不完整"
                    "（缺 content / 工具 JSON 截断 / recovered），本次调用未写入。"
                    f"下一轮【只调用一次 {retry_tool}】（不要同轮并行其它 write），"
                    'arguments 必须包含完整 content；源码须从 #include 到 main 结尾 }。'
                    "宜短而全（少注释），务必保留该文件的全部功能；"
                    "已成功的其它文件不要重写，其余失败文件留到后续轮次逐一重试。"
                    "禁止空调用；禁止 __OMITTED_SOURCE__ /「其余不变」摘要。"
                )
            messages.append({"role": "user", "content": follow})
            if on_event:
                on_event(step, "nudge", {"reason": "missing_write_content"}, follow[:120])

        # 门禁：成功写入且本步未自检 → 先确保双产物就绪，再自动快速自检
        if write_check_discipline and had_successful_write and not had_self_check:
            require_special = None
            if _sc_args.get("skip_special"):
                require_special = False
            elif _sc_args.get("special_only"):
                require_special = True
            ready, prep_msg = tools.ensure_self_check_prereqs(
                skip_recompile=skip_recompile,
                require_special=require_special,
            )
            if on_event:
                on_event(
                    step, "precheck",
                    {"ready": ready, "auto": True, "skip_recompile": sorted(skip_recompile)},
                    _preview(prep_msg, 200),
                )
            if not ready:
                # gen/validator 尚未齐备：不跑自检，提示补写 / 修复编译失败项
                check_ok = False
                if _sc_args.get("special_only"):
                    follow = (
                        "【系统自检前置检查未通过】尚未自动跑 run_self_check。\n"
                        f"{prep_msg}\n\n"
                        "本阶段需写出可编译的 gen_special.cpp（write_special_gen）"
                        "与 check_special.cpp（write_special_check）；"
                        "不要改 gen.cpp / validator.cpp。"
                    )
                elif skip_recompile:
                    follow = (
                        "【系统自检前置检查未通过】尚未自动跑 run_self_check。\n"
                        f"{prep_msg}\n\n"
                        "本步部分 write_* 已失败，系统不会用同一份坏源码再重编译。"
                        "请根据上方 ERROR 修复后重新写出完整源码；"
                        "gen 与 validator 都编译成功后才会自动快速自检。"
                    )
                else:
                    # 按磁盘产物点名：避免「补齐 write_gen/validate」被理解成再刷已成功侧
                    gen_ok = (tools._wd() / _exe("gen")).is_file()
                    val_ok = (tools._wd() / _exe("validator")).is_file()
                    if gen_ok and not val_ok:
                        follow = (
                            "【系统自检前置检查未通过】尚未自动跑 run_self_check。\n"
                            f"{prep_msg}\n\n"
                            "【硬】gen 已编译通过，只缺 validator。\n"
                            "下一轮必须调用 write_validate(完整源码)；"
                            "禁止再 write_gen / 微调 gen / read_file(gen.cpp)。\n"
                            "validator 须含 #include \"testlib.h\" + registerValidation + main，"
                            "禁止摘要/「已写入」冒充源码。"
                        )
                    elif val_ok and not gen_ok:
                        follow = (
                            "【系统自检前置检查未通过】尚未自动跑 run_self_check。\n"
                            f"{prep_msg}\n\n"
                            "【硬】validator 已编译通过，只缺 gen。\n"
                            "下一轮必须调用 write_gen(完整源码)；禁止再 write_validate。"
                        )
                    else:
                        follow = (
                            "【系统自检前置检查未通过】尚未自动跑 run_self_check。\n"
                            f"{prep_msg}\n\n"
                            "请先补齐缺失侧：缺 gen 则 write_gen，缺 validator 则 write_validate"
                            "（可同轮并行）；两者都编译成功后系统才会自动快速自检。"
                            "禁止在已成功的一侧反复空写。"
                        )
                messages.append({"role": "user", "content": follow})
                if verbose:
                    print(f"[step {step}] skip auto self_check: {prep_msg}")
            else:
                if verbose:
                    print(
                        f"[step {step}] auto run_self_check(fast_mode=True) "
                        f"after successful write ({prep_msg})"
                    )
                auto_kwargs = {"fast_mode": True, **_sc_args}
                auto_result, _ = _call_tool("run_self_check", auto_kwargs, step, function=tools.run_self_check, automatic=True)
                # 失败时保留足够长的 FAIL 行供日志复盘（成功仍短预览）
                if isinstance(auto_result, str) and auto_result.startswith("ERROR"):
                    auto_preview = auto_result if len(auto_result) <= 4000 else (
                        auto_result[:3200] + f"\n...[{len(auto_result)} chars]...\n" + auto_result[-600:]
                    )
                    try:
                        fail_path = tools._wd() / "self_check_last_fail.txt"
                        fail_path.write_text(auto_result, encoding="utf-8")
                    except Exception:
                        pass
                else:
                    auto_preview = _preview(auto_result, 200)
                if on_event:
                    on_event(
                        step, "run_self_check",
                        {**auto_kwargs, "auto": True},
                        auto_preview,
                    )

                if isinstance(auto_result, str) and auto_result.startswith("OK"):
                    check_ok = True
                    follow = (
                        "【系统自动快速自检】写入成功后已自动执行 run_self_check(fast_mode=True)，结果 OK。\n"
                        f"{_truncate_for_messages('run_self_check', auto_result)}\n\n"
                        "请立即调用 finish(summary) 结束。"
                        "禁止再 write_gen / write_validate / write_special_gen / write_special_check。"
                    )
                else:
                    check_ok = False
                    if _sc_args.get("special_only"):
                        fix_hint = (
                            "请根据 FAIL 再修改一轮（write_special_gen 和/或 write_special_check），"
                        )
                    else:
                        fix_hint = "请根据 FAIL 再修改一轮（可同轮 write_gen + write_validate），"
                    follow = (
                        "【系统自动快速自检】写入成功后已自动执行 run_self_check(fast_mode=True)，未通过。\n"
                        f"{_truncate_for_messages('run_self_check', auto_result)}\n\n"
                        f"{fix_hint}"
                        "写完后系统会再次自动快速自检。禁止未自检连续多次改写。"
                    )
                messages.append({"role": "user", "content": follow})
                if verbose:
                    print(f"        -> auto_check {_preview(auto_result)}")

        # checker 门禁：成功 write_checker 且本步未自检 → 自动 run_checker_self_check
        if (
            checker_write_discipline
            and had_successful_checker_write
            and not had_checker_self_check
        ):
            if verbose:
                print(f"[step {step}] auto run_checker_self_check after write_checker")
            auto_result, _ = _call_tool("run_checker_self_check", {}, step, function=tools.run_checker_self_check, automatic=True)
            if isinstance(auto_result, str) and auto_result.startswith("ERROR"):
                auto_preview = auto_result if len(auto_result) <= 4000 else (
                    auto_result[:3200] + f"\n...[{len(auto_result)} chars]...\n" + auto_result[-600:]
                )
            else:
                auto_preview = _preview(auto_result, 200)
            if on_event:
                on_event(
                    step, "run_checker_self_check",
                    {"auto": True},
                    auto_preview,
                )
            if isinstance(auto_result, str) and auto_result.startswith("OK"):
                checker_check_ok = True
                follow = (
                    "【系统自动 checker 自检】write_checker 成功后已自动执行 "
                    "run_checker_self_check()，结果 OK。\n"
                    f"{_truncate_for_messages('run_checker_self_check', auto_result)}\n\n"
                    "请立即调用 finish(summary) 结束。禁止再 write_checker。"
                )
            else:
                checker_check_ok = False
                is_system = isinstance(auto_result, str) and "[SYSTEM]" in auto_result
                if is_system and checker_write_charged and "write_checker" in tool_counts:
                    # 环境失败不计入 write 额度，退回本轮成功写入消耗的 1 次
                    tool_counts["write_checker"] = max(
                        0, tool_counts.get("write_checker", 1) - 1
                    )
                if is_system:
                    follow = (
                        "【系统自动 checker 自检】失败原因标注为 [SYSTEM]（环境/标程/生成器），"
                        "不是 checker 逻辑问题；本轮 write_checker 不计入次数。\n"
                        f"{_truncate_for_messages('run_checker_self_check', auto_result)}\n\n"
                        "请直接再调用 run_checker_self_check()，不要 rewrite checker。"
                        "若仍 SYSTEM，单独调用 finish，summary 以「失败：」开头说明环境原因。"
                    )
                else:
                    follow = (
                        "【系统自动 checker 自检】失败原因标注为 [LOGIC]。\n"
                        f"{_truncate_for_messages('run_checker_self_check', auto_result)}\n\n"
                        "请根据 FAIL 再 write_checker 一轮"
                        "（本阶段最多 2 次编译成功的 write_checker；编译失败不计次）；"
                        "写完后系统会再次自动自检。禁止未自检连续改写。"
                    )
            messages.append({"role": "user", "content": follow})
            if verbose:
                print(f"        -> auto_checker_check {_preview(auto_result)}")

        # 阶段切换：write_range 成功后再从 range 阶段切到 gen 阶段，避免 range 还没写好就进入 coding。
        if stage_prompts is not None and current_stage == "range" and range_written_ok:
            current_stage, schemas = _switch_stage(
                messages,
                current_stage,
                "gen",
                stage_prompts,
                stage_tool_schemas=stage_tool_schemas,
                current_schemas=schemas,
                verbose=verbose,
                step=step,
            )

    return "预算用尽"
