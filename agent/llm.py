"""封装 LLM 调用 + tool calling。

使用 OpenAI 兼容接口，可对接 OpenAI 官方或 DeepSeek / 通义 / 智谱等
提供 OpenAI 兼容端点的服务，只需在 .env 里改 base_url / model。

注意：部分网关（openresty）对请求体有大小限制，会返回 413。
因此发请求前会对历史消息做压缩：截断超大 tool 结果，并把已写入磁盘的
write_gen / write_validate 源码参数从历史里换成摘要。

对 429 / 5xx / 连接超时做指数退避重试；单任务可用 LLM_MAX_TOTAL_TOKENS 限预算。
"""
import hashlib
import json
import os
import random
import re
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from dotenv import load_dotenv
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)

from config.settings import get_settings
from utils.runtime_paths import env_file

from . import call_chain
from .trace import get_trace_path

load_dotenv(env_file())


class TokenBudgetExceeded(RuntimeError):
    """单次任务累计 token 超出 LLM_MAX_TOTAL_TOKENS。"""


@dataclass
class Action:
    """LLM 决定的一步动作。"""
    name: str            # 工具名，或 "finish"
    args: dict           # 参数
    tool_call_id: str = ""   # 对应 assistant tool_calls 的 id，回传 tool 消息时要用
    raw_content: str = ""


@dataclass
class TokenUsage:
    """单次任务内累计的 token 用量（按线程隔离）。"""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    embedding_tokens: int = 0
    chat_calls: int = 0
    embedding_calls: int = 0

    def add_chat(self, usage: Any) -> None:
        if usage is None:
            return
        pt = int(getattr(usage, "prompt_tokens", None) or 0)
        ct = int(getattr(usage, "completion_tokens", None) or 0)
        tt = getattr(usage, "total_tokens", None)
        if tt is None:
            tt = pt + ct
        else:
            tt = int(tt or 0)
        self.prompt_tokens += pt
        self.completion_tokens += ct
        self.total_tokens += tt
        self.chat_calls += 1

    def add_embedding(self, usage: Any) -> None:
        if usage is None:
            return
        # embedding 通常只有 prompt_tokens / total_tokens
        pt = int(getattr(usage, "prompt_tokens", None)
                 or getattr(usage, "total_tokens", None)
                 or 0)
        self.embedding_tokens += pt
        self.embedding_calls += 1

    def as_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "embedding_tokens": self.embedding_tokens,
            "chat_calls": self.chat_calls,
            "embedding_calls": self.embedding_calls,
        }

    def format_brief(self) -> str:
        parts = [
            f"prompt={self.prompt_tokens}",
            f"completion={self.completion_tokens}",
            f"total={self.total_tokens}",
            f"calls={self.chat_calls}",
        ]
        if self.embedding_tokens or self.embedding_calls:
            parts.append(f"embed={self.embedding_tokens}(calls={self.embedding_calls})")
        return " ".join(parts)


_usage_local = threading.local()


def reset_token_usage() -> None:
    """清空当前线程的 token 累计（每个 Job worker 启动时调用）。"""
    _usage_local.usage = TokenUsage()
    _usage_local.sink = None


def set_token_usage_sink(callback) -> None:
    """设置用量变更回调（例如把累计写回 Job），传 None 取消。"""
    _usage_local.sink = callback


def get_token_usage() -> dict[str, int]:
    """返回当前线程累计用量的快照。"""
    usage = getattr(_usage_local, "usage", None)
    if usage is None:
        return TokenUsage().as_dict()
    return usage.as_dict()


def format_token_usage(usage: dict | None = None) -> str:
    """把用量 dict 格式化成一行可读摘要。"""
    u = usage if usage is not None else get_token_usage()
    tu = TokenUsage(
        prompt_tokens=int(u.get("prompt_tokens") or 0),
        completion_tokens=int(u.get("completion_tokens") or 0),
        total_tokens=int(u.get("total_tokens") or 0),
        embedding_tokens=int(u.get("embedding_tokens") or 0),
        chat_calls=int(u.get("chat_calls") or 0),
        embedding_calls=int(u.get("embedding_calls") or 0),
    )
    return tu.format_brief()


def _current_usage() -> TokenUsage:
    usage = getattr(_usage_local, "usage", None)
    if usage is None:
        usage = TokenUsage()
        _usage_local.usage = usage
    return usage


def _notify_usage() -> None:
    sink = getattr(_usage_local, "sink", None)
    if callable(sink):
        try:
            sink(get_token_usage())
        except Exception:
            pass


def _resolve_client_creds(prefix: str) -> tuple[str, str | None]:
    """解析 (api_key, base_url)；逻辑与旧 _openai_client 一致，但可 hash 供缓存。"""
    s = get_settings()
    if prefix == "EMBEDDING_":
        key = (s.embedding_api_key or "").strip()
        base = (s.embedding_base_url or "").strip() or None
        if not key:
            key = (s.llm_api_key or "").strip()
            base = (s.llm_base_url or "").strip() or None
    else:
        key = (s.llm_api_key or "").strip()
        base = (s.llm_base_url or "").strip() or None
    # Settings 未读到时再看 os.environ（兼容旧调用路径）
    if not key:
        key = os.getenv(f"{prefix}API_KEY" if prefix else "LLM_API_KEY", "")
        base = os.getenv(f"{prefix}BASE_URL" if prefix else "LLM_BASE_URL") or None
        if not key and prefix:
            key = os.getenv("LLM_API_KEY", "")
            base = os.getenv("LLM_BASE_URL") or None
    return key, base


@lru_cache(maxsize=4)
def _cached_openai_client(prefix: str, key: str, base: str | None) -> OpenAI:
    """按 (prefix, key, base) 缓存 OpenAI 客户端，复用 httpx 连接池与 TLS 会话。

    key 作为 cache key 的一部分：换 key/base 时自动建新 client，旧 client 留在 cache 里
    直到 maxsize 淘汰（最多 4 个，足够 chat/embedding + 切换 key 场景）。
    """
    return OpenAI(api_key=key or "missing", base_url=base)


def _openai_client(prefix: str = "") -> OpenAI:
    """根据 Settings / 环境变量创建（并缓存）OpenAI 兼容客户端。

    prefix 为空时读取 LLM_API_KEY / LLM_BASE_URL；
    prefix 为 EMBEDDING_ 时读取 EMBEDDING_API_KEY / EMBEDDING_BASE_URL。
    如果带 prefix 的变量未设置，则回退到不带 prefix 的变量（向后兼容）。
    """
    key, base = _resolve_client_creds(prefix)
    return _cached_openai_client(prefix, key, base)


def _chat_client() -> OpenAI:
    return _openai_client("")


def _embedding_client() -> OpenAI:
    return _openai_client("EMBEDDING_")


def _model() -> str:
    return (get_settings().llm_model or os.getenv("LLM_MODEL") or "gpt-4o-mini").strip()


def _embedding_model() -> str:
    return (
        get_settings().llm_embedding_model
        or os.getenv("LLM_EMBEDDING_MODEL")
        or "text-embedding-3-small"
    ).strip()


def _max_tokens() -> int | None:
    """聊天补全 max_tokens（含 tool arguments）。

    LLM_MAX_TOKENS：正整数启用；0 用默认 24576；负数表示不传该参数。
    """
    n = int(get_settings().llm_max_tokens)
    if n < 0:
        return None
    if n == 0:
        return 24576
    return n


def embedding_configured() -> bool:
    """是否单独配置了 Embedding 服务。

    仅当设置了 EMBEDDING_API_KEY 时视为可用。
    未配置时不应走 RAG（避免误用 chat 的 DeepSeek 等去调 embedding 接口失败）。
    """
    key = (get_settings().embedding_api_key or "").strip()
    if key:
        return True
    return bool((os.getenv("EMBEDDING_API_KEY") or "").strip())


def _check_token_budget() -> None:
    """调用前检查累计用量；超限抛 TokenBudgetExceeded。"""
    limit = int(get_settings().llm_max_total_tokens or 0)
    if limit <= 0:
        return
    usage = _current_usage()
    if usage.total_tokens >= limit:
        raise TokenBudgetExceeded(
            f"已用 {usage.total_tokens} tokens，达到上限 LLM_MAX_TOTAL_TOKENS={limit}"
        )


def _is_retryable_llm_error(exc: BaseException) -> bool:
    """429 / 5xx / 连接超时可重试；413 不可重试。"""
    if isinstance(exc, TokenBudgetExceeded):
        return False
    if isinstance(exc, (RateLimitError, APIConnectionError, APITimeoutError)):
        return True
    if isinstance(exc, APIStatusError):
        code = getattr(exc, "status_code", None)
        if code == 413:
            return False
        if code == 429 or (isinstance(code, int) and code >= 500):
            return True
    err = str(exc)
    if "413" in err or "Request Entity Too Large" in err:
        return False
    lower = err.lower()
    if "429" in err or "rate limit" in lower or "too many requests" in lower:
        return True
    for code in ("500", "502", "503", "504"):
        if code in err:
            return True
    return False


def _retry_wait_seconds(attempt: int) -> float:
    """指数退避 + 抖动；夹在 min/max 之间。attempt 从 0 起。"""
    s = get_settings()
    base = float(s.llm_retry_min_wait)
    cap = float(s.llm_retry_max_wait)
    wait = min(cap, base * (2 ** attempt))
    jitter = random.uniform(0, max(0.1, wait * 0.2))
    return min(cap, wait + jitter)


def _create_with_retry(create_fn, *, label: str = "chat", model: str | None = None, messages: list | None = None):
    """对瞬时失败做有限次指数退避重试。"""
    s = get_settings()
    max_retries = max(0, int(s.llm_retry_max))
    last_exc: BaseException | None = None
    operation = label if label in ("chat", "chat_text", "embed") else "other"
    provenance = {}
    if get_trace_path() is not None:
        # A compatible gateway's model field may contain private routing IDs or a URL.
        if isinstance(model, str) and model:
            provenance["model_sha256"] = hashlib.sha256(model.encode("utf-8", errors="surrogatepass")).hexdigest()
        systems = [msg.get("content") for msg in messages or [] if msg.get("role") == "system"]
        if systems and all(isinstance(value, str) for value in systems):
            # A single system message uses the same byte signature as the Web workers.
            data = (systems[0].encode("utf-8", errors="surrogatepass") if len(systems) == 1 else
                    b"system-list\0" + json.dumps(systems, ensure_ascii=True, separators=(",", ":")).encode("ascii"))
            provenance["prompt_revision"] = hashlib.sha256(data).hexdigest()
    for attempt in range(max_retries + 1):
        try:
            with call_chain.span("llm.request", operation=operation, attempt=attempt + 1, **provenance):
                return create_fn()
        except Exception as e:
            last_exc = e
            err = str(e)
            if "413" in err or "Request Entity Too Large" in err:
                raise RuntimeError(
                    "LLM 请求体过大被网关拒绝 (413)。已启用历史压缩；"
                    "若仍出现，请缩短标程/题面，或减少 Agent 重写 gen 的次数。"
                    f"\n原始错误: {err[:300]}"
                ) from e
            if attempt >= max_retries or not _is_retryable_llm_error(e):
                raise
            wait = _retry_wait_seconds(attempt)
            print(
                f"[llm] {label} 瞬时失败 ({type(e).__name__})，"
                f"{wait:.1f}s 后重试 ({attempt + 1}/{max_retries})…"
            )
            time.sleep(wait)
    assert last_exc is not None
    raise last_exc

# 网关 413 防护：按场景配置不同工具结果的上下文占用上限（字符）
# tool 结果：按工具类型决定保留多少（关键信息多的多留，大输出少留）
_TOOL_RESULT_LIMITS = {
    "write_gen": 0,          # 只保留成功/失败状态，源码已写盘，0 表示后续压缩成 stub
    "write_validate": 0,
    "write_checker": 0,
    "write_range": 800,      # 保留 range.json 整体，因为内容不大且常被参考
    "write_file": 0,
    "run_gen": 400,          # 成功输出只需典型头尾+统计
    "run_validate": 1200,    # 失败时 stderr 要保留，成功可很短
    "run_std": 1200,         # 同上
    "run_self_check": 2500,  # 修复刚需，保留相对完整
    "run_checker": 1200,
    "run_checker_self_check": 2000,
    "read_file": 3000,       # 读文件结果，可保留较完整，但大文件仍由工具层截断
    "read_range": 1200,
    "finish": 500,
    "use_builtin_checker": 300,
    "use_checker_template": 300,
}
_DEFAULT_TOOL_RESULT_LIMIT = 2500

# 写入类工具参数里的大段源码：超过限额就换成 stub，禁止回写
_WRITE_TOOLS = {"write_gen", "write_validate", "write_checker", "write_range", "write_file"}
_WRITE_ARG_CONTENT_LIMIT = 400  # 超过此长度就 stub

# 输入类参数（run_validate/run_std 的 input_text）通常体积大，仅保留引用
_INPUT_TOOLS = {"run_validate", "run_std"}
_INPUT_TEXT_LIMIT = 400

# 折叠阈值：当历史超过此轮数，早期成功步只保留一行摘要
_HISTORY_FOLD_AFTER_STEPS = 6


def _truncate(s: str, limit: int) -> str:
    if s is None:
        return ""
    if len(s) <= limit:
        return s
    # 修复类关键信息（ERROR / 行号）常在尾部，保留更多尾部
    if "ERROR" in s or "FAIL" in s or "failed" in s:
        head = max(0, limit // 4 - 30)
        tail = limit - head - 30
    else:
        head = limit // 2 - 15
        tail = limit - head - 30
    return f"{s[:head]}\n...[{len(s)} chars truncated]...\n{s[-tail:]}"


def _is_tool_diagnostic(content: str) -> bool:
    lowered = content.lower()
    return any(marker in lowered for marker in ("error", "fail", "must_fix", "必须修"))


def _fold_old_steps(messages: list[dict]) -> None:
    """按 assistant 工具调用轮计数，同一轮的全部结果具有相同保留期限。"""
    newer_turns = 0
    for msg in reversed(messages):
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            newer_turns += 1
        elif msg.get("role") == "tool" and newer_turns >= _HISTORY_FOLD_AFTER_STEPS:
            content = msg.get("content") or ""
            if len(content) > 600 and not _is_tool_diagnostic(content):
                msg["content"] = f"[step result] {len(content)} chars (success/non-error, folded)"


def compact_messages(messages: list[dict]) -> list[dict]:
    """按场景压缩历史，降低 413 风险。原地修改 messages 并返回。

    策略：
    - tool 结果按工具类型定额截断（ERROR 优先保留，尾部多留）
    - 已执行过的 write_* 工具参数里的 content → 改成 stub（保留磁盘指针）
    - 已执行过的 run_validate/run_std 的 input_text → 截断
    - 历史步数过多时，折叠早期非 ERROR 成功消息

    调用时机：每轮发 LLM 请求之前。此时上一轮的 tool_calls 早已执行完毕，
    Action.args 已解析在内存里，历史里的完整源码可以安全换成摘要。
    """
    # 1. 折叠早期成功步（只保留摘要，不丢太多细节，因为磁盘是权威）
    # 注：这里对步数做轻量折叠，不删除；后续错误信息仍保留
    tool_count = sum(1 for m in messages if m.get("role") == "tool")
    if tool_count > _HISTORY_FOLD_AFTER_STEPS * 2:
        _fold_old_steps(messages)

    # 2. 处理 assistant tool_calls：源码参数 stub + input_text 截断
    for msg in messages:
        role = msg.get("role")
        if role != "assistant" or not msg.get("tool_calls"):
            continue

        new_tcs = []
        for tc in msg["tool_calls"]:
            tc = dict(tc)
            fn = dict(tc.get("function") or {})
            name = fn.get("name") or ""
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except (ValueError, RecursionError):
                args = None
            if not isinstance(args, dict):
                # Keep the original call paired with its tool error for the next round.
                new_tcs.append(tc)
                continue

            changed = False
            if name in _WRITE_TOOLS and "content" in args:
                content = args.get("content") or ""
                if isinstance(content, str) and len(content) > _WRITE_ARG_CONTENT_LIMIT:
                    path_hint = {
                        "write_gen": "gen.cpp",
                        "write_validate": "validator.cpp",
                        "write_checker": "checker.cpp",
                        "write_range": "range.json",
                        "write_file": args.get("path", "file"),
                    }.get(name, "file")
                    # 保留开头片段帮助模型记忆结构，但明确禁止把摘要当源码再 write
                    head = content[:180].replace("\n", "\\n")
                    args["content"] = (
                        f"__OMITTED_SOURCE__ file={path_hint} chars={len(content)}; "
                        f"head={head}...; "
                        f"FULL file is on disk — call read_file(\"{path_hint}\") to recover. "
                        f"Never pass this stub back to any write_* tool."
                    )
                    changed = True
            if name in _INPUT_TOOLS and "input_text" in args:
                t = args.get("input_text") or ""
                if isinstance(t, str) and len(t) > _INPUT_TEXT_LIMIT:
                    args["input_text"] = _truncate(t, _INPUT_TEXT_LIMIT)
                    changed = True
            if changed:
                fn["arguments"] = json.dumps(args, ensure_ascii=False)
                tc["function"] = fn
            new_tcs.append(tc)
        msg["tool_calls"] = new_tcs

    # 3. 处理 tool 结果：按工具类型定额截断
    # 先建一次 tool_call_id -> name 索引（O(n)），避免每个 tool 消息都反向扫一遍 messages（O(n²)）
    tc_id_to_name: dict[str, str] = {}
    for msg in messages:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            for tc in msg["tool_calls"]:
                tc_id = tc.get("id")
                if tc_id:
                    tc_id_to_name[tc_id] = (tc.get("function") or {}).get("name", "")
    for msg in messages:
        if msg.get("role") != "tool":
            continue
        c = msg.get("content") or ""
        # 从索引查工具名；找不到则用默认限额
        tc_id = msg.get("tool_call_id")
        name = tc_id_to_name.get(tc_id, "") if tc_id else ""
        limit = _TOOL_RESULT_LIMITS.get(name, _DEFAULT_TOOL_RESULT_LIMIT)
        if limit == 0 and _is_tool_diagnostic(c):
            # Failed writes may carry the actionable compiler diagnostic after the first line.
            limit = _DEFAULT_TOOL_RESULT_LIMIT
        if limit > 0 and len(c) > limit:
            msg["content"] = _truncate(c, limit)
        elif limit == 0:
            # 对写盘工具：只保留是否成功/失败，不保留源码或详细输出
            first_line = (c or "").splitlines()[0] if c else ""
            msg["content"] = f"[{name}] {first_line[:120]}"

    # 4. 超长 user 兜底
    for msg in messages:
        if msg.get("role") == "user":
            c = msg.get("content") or ""
            if len(c) > 60000:
                msg["content"] = _truncate(c, 60000)

    return messages


def chat(messages: list[dict], tool_schemas: list[dict]) -> list[Action]:
    """发一轮对话，返回模型决定要执行的动作列表。

    可能返回多个（一次可调多个工具），也可能没有动作（纯文本回复）。
    """
    _check_token_budget()

    create_kwargs: dict[str, Any] = {
        "model": _model(),
        # Compaction changes tool content and replaces argument dictionaries. Keep
        # the canonical call/result history for subsequent rounds and retries.
        "messages": compact_messages([msg.copy() for msg in messages]),
    }
    if tool_schemas:
        create_kwargs.update(tools=tool_schemas, tool_choice="auto")
    mt = _max_tokens()
    if mt is not None:
        create_kwargs["max_tokens"] = mt

    client = _chat_client()
    resp = _create_with_retry(
        lambda: client.chat.completions.create(**create_kwargs),
        label="chat", model=create_kwargs["model"], messages=create_kwargs["messages"],
    )

    _current_usage().add_chat(getattr(resp, "usage", None))
    _notify_usage()

    msg = resp.choices[0].message

    # 把 assistant 这条消息原样塞回上下文（保留 tool_calls 结构）
    assistant_msg: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
    if msg.tool_calls:
        assistant_msg["tool_calls"] = [tc.model_dump() for tc in msg.tool_calls]
    messages.append(assistant_msg)

    if not msg.tool_calls:
        # 模型没调工具，只返回了文本。不再直接当成 finish——
        # 否则 LLM 偶尔「解释一下思路」就会让 Agent 立刻终止，连 gen 都没写。
        # 返回空列表，由 core.py 的循环决定是 nudge 还是 finish。
        return []

    actions: list[Action] = []
    for tc in msg.tool_calls:
        name = tc.function.name
        args = parse_tool_arguments(tc.function.arguments or "")
        actions.append(Action(name=name, args=args, tool_call_id=tc.id, raw_content=msg.content or ""))
    return actions


def _unescape_json_string_body(body: str) -> str:
    """把 JSON 字符串字面量主体（不含两端引号）反转义；允许末尾未闭合。"""
    out: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        c = body[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        if i + 1 >= n:
            break  # 截断在反斜杠上
        nxt = body[i + 1]
        simple = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f"}
        if nxt in simple:
            out.append(simple[nxt])
            i += 2
            continue
        if nxt == "u" and i + 5 < n:
            hexpart = body[i + 2 : i + 6]
            try:
                out.append(chr(int(hexpart, 16)))
                i += 6
                continue
            except ValueError:
                pass
        out.append(nxt)
        i += 2
    return "".join(out)


def _recover_content_from_truncated_json(raw: str) -> str | None:
    """从被截断的 tool arguments JSON 里尽量抠出 content 字符串。"""
    m = re.search(r'"content"\s*:\s*"', raw)
    if not m:
        return None
    body = raw[m.end() :]
    # 若存在未转义的结束引号则截到那里；否则整段当作截断源码
    chunks: list[str] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\":
            if i + 1 >= len(body):
                break
            chunks.append(body[i : i + 2])
            i += 2
            continue
        if c == '"':
            break
        chunks.append(c)
        i += 1
    text = _unescape_json_string_body("".join(chunks))
    return text if text.strip() else None


def _invalid_json_constant(value: str):
    raise ValueError(f"{value} is not a JSON number")


def parse_tool_arguments(raw: str) -> dict:
    """Only a complete JSON object can be dispatched. Recovery is diagnostic only."""
    s = raw.strip() if isinstance(raw, str) else ""
    failure = {"_args_parse_failed": True, "_raw_args_preview": s[:200]}
    try:
        obj = json.loads(s, parse_constant=_invalid_json_constant)
        return obj if isinstance(obj, dict) else failure
    except (ValueError, RecursionError):
        pass

    recovered = _recover_content_from_truncated_json(s)
    if recovered is not None:
        args: dict[str, Any] = {**failure, "content": recovered, "_args_recovered": True}
        # 顺带抠 scheme_id / path 等短字段
        for key in ("scheme_id", "path", "summary", "name"):
            km = re.search(rf'"{key}"\s*:\s*"([^"\\]*(?:\\.[^"\\]*)*)"', s)
            if km:
                try:
                    args[key] = json.loads(f'"{km.group(1)}"')
                except json.JSONDecodeError:
                    args[key] = km.group(1)
        return args

    # 模型有时直接把源码当 arguments（无 JSON 包装）
    if any(k in s for k in ("#include", "registerGen", "registerValidation", "registerTestlibCmd")):
        return {**failure, "content": s, "_args_recovered": True}

    # 最后尝试：单引号 JSON / 尾逗号
    try:
        fixed = s.replace("'", '"')
        fixed = re.sub(r",\s*}", "}", fixed)
        obj = json.loads(fixed, parse_constant=_invalid_json_constant)
        if isinstance(obj, dict):
            return {**obj, **failure, "_args_recovered": True}
    except (ValueError, RecursionError):
        pass
    return failure


def chat_text(system: str, user: str, temperature: float = 0.3) -> str:
    """无工具的纯文本补全，用于题面简化 / 美化等。"""
    _check_token_budget()
    create_kwargs: dict[str, Any] = {
        "model": _model(),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
    }
    mt = _max_tokens()
    if mt is not None:
        create_kwargs["max_tokens"] = mt
    client = _chat_client()
    resp = _create_with_retry(
        lambda: client.chat.completions.create(**create_kwargs),
        label="chat_text", model=create_kwargs["model"], messages=create_kwargs["messages"],
    )
    _current_usage().add_chat(getattr(resp, "usage", None))
    _notify_usage()
    return (resp.choices[0].message.content or "").strip()


def embed_text(text: str) -> list[float]:
    """获取文本的 embedding 向量。使用 OpenAI 兼容的 embeddings 接口。

    若服务不支持 embedding 或调用失败，会抛出异常，由调用方决定是否回退。
    """
    if not text or not text.strip():
        raise ValueError("embed_text 输入不能为空")
    text = text.strip()
    # 对超长文本做截断，避免部分网关限制
    if len(text) > 8000:
        text = text[:4000] + "\n...[truncated]...\n" + text[-2000:]
    model = _embedding_model()
    client = _embedding_client()
    try:
        resp = _create_with_retry(
            lambda: client.embeddings.create(model=model, input=text),
            label="embed", model=model,
        )
    except Exception as e:
        err = str(e)
        raise RuntimeError(f"embedding 调用失败 (model={model}): {err[:300]}") from e
    _current_usage().add_embedding(getattr(resp, "usage", None))
    _notify_usage()
    return resp.data[0].embedding
