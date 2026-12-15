"""Draft generator/validator sources with the owner's personal model when materials omit them."""
from __future__ import annotations

import json
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from .chat_stream import ChatStreamInterrupted, answer_text, chat_text, think_text
from .http import WebError
from .model_usage import TokenUsage
from .models import ModelConfigRevision, Problem, ProblemRevision, Run
from .program_repair import ensure_testlib_registration, ensure_validator_token_separators
from .provider_client import revision_client
from .schemas import Materials
from .security import content_digest
from .workflow.planning import Policy, plan_json_text

AUTO_FILL_MARK = "/* get-data:auto-fill-pending */"
_FENCE = re.compile(r"```(?:\w+)?\s*([\s\S]*?)```")

SYSTEM_GEN = """你是 ACM 数据生成器编码专家。把题面、标程和 range.json 写成一份可编译的生成器，不要重新发明约束。
最终对用户可见的回答必须是一个完整 JSON 对象：{"generator_source":"..."}，值为完整源码；不要 Markdown，不要写工具名。
思考过程里的草稿不能代替这段可见 JSON；可见回答里不要解释、不要前言。
【gen 不是标程】stdout 只能是测例输入，标程从这份输入算出答案。禁止打印答案、失败文案或解释。
【头文件】C++ 必须先 #include "testlib.h"，再 #include <bits/stdc++.h> 与 using namespace std。testlib 要盖住编译器自带的 random。不要混用 generator.h。禁止 rand、srand、mt19937 和 random_shuffle；打乱用 shuffle，排列用 rnd.perm(n, 1)。同一组命令行参数必须得到同一份输出。
硬性要求：
1. 从工作目录读取 range.json；命令行接收 --seed --type --index --count；向 stdout 写一组输入。
2. main 必须是 int main(int argc, char* argv[])，第一句可执行语句是 registerGen(argc, argv, 1); 禁止只用 rnd。
3. 每个 range.edge_cases 名称以及 random/small/stress（若出现）都要有对应 --type 分支。
4. 输出格式跟输入说明和标程读入顺序。有规模头才先打印 T 或 n；无规模头时第一个 token 就是业务字段。同行多个整数用空格分隔，行末一个换行，文件开头不要空行。用 printf，不要 endl。
5. 在任何 type 分支之前消费全部参数，type 必须是字符串：
   int seed = opt<int>("seed"); string type = opt<string>("type", "random");
   int index = opt<int>("index", 0); int count = opt<int>("count", 27); (void)seed;
   禁止 opt<int>("type")，禁止只在 random 分支里读 index。
6. 规模按轴做小/中/大排列组合。解轴必须是：
   int bA = index % 3, bB = (index / 3) % 3, bC = (index / 9) % 3;
   bA=组数，bB=规模（禁止改成 index%3），bC=数值。0 小、1 中、2 大。缺的轴不要取模。
   分档用互不重叠区间，优先采用 range.json 的 special_constraints。没有写出上下界时用：
   long long span = R - L;
   小 rnd.next(L, L + max(0LL, span / 20))；中 rnd.next(L + span * 3 / 10, L + span * 5 / 10)；大 rnd.next(L + span * 9 / 10, R)。
   调用前保证 lo<=hi。禁止数值全程 rnd.next(L, R)，禁止只抽很小的一段。
   大档（档位 2，以及打满上界的 edge）先建有限域 pool，循环里只从 pool 取下标；禁止循环体内每次 rnd.next 出新值。小档可以值互异。
   pool 长度 K 不超过 2000，并优先采用 range.json special_constraints 里写出的 K。值域宽度 ≥10000 时 K≤min(2000,max(200,宽度/20))。禁止 O(n^2) 建池。
   有总和上限 S 时必须写成 remain 拆分，禁止先抽大 n 再反推组数：
   if (bA == 2) bB = 0;
   long long remain = S;
   for (int gi = 0; gi < T; ++gi) {
     long long cap = min((long long)n_max, remain / (T - gi));
     long long hint = /* bB 对应档的目标 */;
     long long n_i = max((long long)n_min, min(hint, cap));
     remain -= n_i;
   }
   big_T_small_n：组数上界且每组规模用小档。small_T_big_n：组数很小且单组规模靠近上界。edge_Tmax / edge_nmax 打对应上界。只有 edge_x_min / edge_x_max 才让该变量精确取 min 或 max。
   small 固定小档。stress 组数取上界，元素用大档 pool，不要全是小整数。rnd.next 只有两个数值参数，禁止 rnd.next(lo, hi, decimals)。小数用整数放大后再打印。
7. 单组须在 30 秒内写完，stress 组 120 秒内写完。时限比旧的 5 秒宽，但不能靠把时限写满：无界拒绝采样、循环内每次出新值、O(n^2) 建池仍然算超时。凑唯一值先 uni=min(目标, 域基数)。else if 的字符串与 range.json edge_cases 逐字相同。
   源码完整可编译，禁止省略、伪代码或“其余同上”。尽量短小但仍覆盖全部类型。
8. Python 解析 argv 并用 print，不要 include testlib。只用 random.Random(seed)，不要 random.seed 改全局状态。按同样的 bA/bB/bC 分档采样。
9. 树和图只借用常见结构，仍然用 rnd，不引入其它库。树的 type 至少覆盖 chain（链，父亲是 i-1）、star（菊花，父亲是 1）和 random（父亲在 1..i-1，或限制最大度数）。简单图不要两两枚举所有点对；边多时抽样，保证无自环、无重边。printf 打印，行末一个换行，行内不要多余空格。字符串用 rnd.next("[a-z]{长度}")。浮点按 decimals 先放大成整数再打印。档内再偏大或偏小时用 rnd.wnext(L, R, t)，t>0 偏向 R，t<0 偏向 L；分档区间仍以 special_constraints 为准。"""

SYSTEM_VAL = """你是 ACM 校验器编码专家。按标程读入顺序写校验器，只验范围和结构，不验空格或换行。
最终对用户可见的回答必须是一个完整 JSON 对象：{"validator_source":"..."}，值为完整源码；不要 Markdown。
思考过程里的草稿不能代替这段可见 JSON；可见回答里不要解释、不要前言。
【硬政策】registerValidation 后必须 inf.strict = false。禁止 readSpace、readEoln 和裸 readEof。
收尾必须 inf.skipBlanks(); inf.readEof();。无规模头必须 while (!inf.seekEof())，禁止 while (!inf.eof())。
硬性要求：
1. 从 stdin 读入输入，合法退出码 0，非法非 0；读入字段顺序必须与标程、生成器一致。
2. C++ 必须 #include "testlib.h"。main 的第一句可执行语句是 registerValidation(argc, argv);，下一句必须是 inf.strict = false;
3. 整数用 inf.readInt 或 inf.readLong。每个 read 的名字必须是题面里的字段名，失败时要能看出是哪个字段、读到了什么。readLong 的上下界必须带 LL，例如 inf.readLong(1LL, 1000000000LL, "n")，禁止 inf.readLong(1, 1e9)。禁止用 readToken / readWord 读整数。
4. 不要调用 readEoln、readSpace，也不要按行 readLine 来卡格式。多一个空格、少一个换行、空行或行尾空白都不是错误，空白由 strict=false 跳过。无规模头、读到文件尾时用 while (!inf.seekEof())，禁止 while (!inf.eof())。
5. 收尾必须是 inf.skipBlanks(); inf.readEof(); 禁止裸 inf.readEof()。
6. 骨架（按题面字段和 range.json 上下界替换）：
int main(int argc, char* argv[]) {
    registerValidation(argc, argv);
    inf.strict = false;
    long long T = inf.readLong(1LL, 1000000LL, "T");
    for (long long i = 0; i < T; ++i) inf.readLong(1LL, 1000000LL, "n");
    inf.skipBlanks();
    inf.readEof();
    return 0;
}
7. 单个不含空格的字符串用 inf.readToken() 或 inf.readToken(pattern, "S")。禁止在 readInt/readLong 之后立刻 readLine/readString 去读下一行。超 long long 的整数用 readToken 读十进制串。源码完整可编译，禁止省略。
8. Python 用 sys.stdin.read().split() 按任意空白切分，不要要求固定空格数或行尾。用 sys.exit，不要 include testlib。有结构性质才写检查，不要编造约束。
9. 结构不合法用 ensuref(false, "原因") 说明，例如树要有 n-1 条边、点编号在 1..n、图无自环。不要用 ensuref 检查空格或换行。"""


def is_auto_fill_pending(source: str) -> bool:
    return AUTO_FILL_MARK in source


def placeholder_programs(language: str) -> tuple[str, str, str]:
    if language == "cpp":
        body = f"{AUTO_FILL_MARK}\n#include <cstdio>\nint main(){{return 1;}}\n"
        return ".cpp", body, body
    if language == "python":
        body = f"{AUTO_FILL_MARK}\nraise SystemExit(1)\n"
        return ".py", body, body
    raise WebError(409, "MATERIALS_INCOMPLETE", "题目资料语言无效。")


def owner_config(db: Session, owner_id: UUID) -> ModelConfigRevision | None:
    return db.scalar(select(ModelConfigRevision).where(ModelConfigRevision.owner_id == owner_id)
                     .order_by(ModelConfigRevision.id.desc()).limit(1))


def can_auto_fill(db: Session, owner_id: UUID) -> bool:
    config = owner_config(db, owner_id)
    if config is None:
        return False
    try:
        Policy.from_revision(config, owner_id)
    except ValueError:
        return False
    return True


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…(截断)"


def _unwrap(source: str) -> str:
    text = source.strip()
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    return text


def _stream_reason_message(reason: str | None, role: str) -> str:
    if reason == "length":
        return (
            f"自动补齐{role}时输出被截断（思考或正文占满了输出上限，未能写出完整 JSON）。"
            "请在设置中提高 max_output_tokens 后重试，或手动填写源码。"
        )
    if reason in {None, "null"}:
        return f"自动补齐{role}时模型连接中断，请重试。"
    if reason in {"content_filter", "content_filter_end"}:
        return f"自动补齐{role}被模型安全策略拦截，请改写题面敏感表述或手动填写源码。"
    return f"自动补齐{role}未正常结束（{reason}）。请重试或手动填写源码。"


def _json_candidate(raw: str) -> str:
    """Prefer a JSON object slice; empty when nothing usable is present."""
    text = plan_json_text(raw or "")
    if text and text.lstrip().startswith("{"):
        return text
    return ""


def _parse_source(raw: str, language: str, field: str) -> str:
    text = _json_candidate(raw) or (raw or "").strip()
    if not text:
        raise ValueError("模型未返回可解析的 JSON")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        preview = text[:160].replace("\n", " ")
        raise ValueError(f"无法解析 JSON（{error}）。开头：{preview}") from error
    if not isinstance(payload, dict):
        raise ValueError("模型未返回对象")
    source = _unwrap(str(payload.get(field) or ""))
    if not source:
        raise ValueError(f"模型未给出完整 {field}")
    if language == "cpp" and ("#include" not in source or "main" not in source):
        raise ValueError(f"{field} 不像完整 C++ 程序")
    if language == "python" and field == "generator_source":
        if "print" not in source and "argv" not in source and "sys.argv" not in source:
            raise ValueError("生成器源码不像可用的 Python 程序")
    if len(source) > 128_000:
        raise ValueError("源码超过长度上限")
    if "\x00" in source or is_auto_fill_pending(source):
        raise ValueError("源码非法或仍为占位内容")
    if field == "checker_source":
        if language == "cpp":
            source = ensure_testlib_registration(source, "checker")
            if "registerTestlibCmd" not in source:
                raise ValueError("特殊判题缺少 registerTestlibCmd")
        elif "argv" not in source and "sys.argv" not in source:
            raise ValueError("特殊判题需要从命令行读取输入和输出文件")
        return source
    if language == "cpp":
        role = "generator" if field == "generator_source" else "validator"
        source = ensure_testlib_registration(source, role)
        if role == "generator" and "testlib.h" in source and "registerGen" not in source:
            raise ValueError("生成器缺少 registerGen(argc, argv, 1)")
        if role == "validator" and "testlib.h" in source and "registerValidation" not in source:
            raise ValueError("校验器缺少 registerValidation(argc, argv)")
        if role == "validator":
            source = ensure_validator_token_separators(source)
    return source


_CONTINUE_ROUNDS = 3
_CONTINUE_SYSTEM = """上一次输出因为长度上限在半截处停下。请从截断处的下一个字符接着写，只输出还没出现的后半段。
不要重复已有内容，不要 Markdown，不要解释。一直写到 JSON 对象以及其中的字符串都闭合。"""


def _json_closed(raw: str) -> bool:
    text = plan_json_text(raw)
    if not text:
        return False
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return False
    return isinstance(payload, dict) and bool(payload)


def _append_continuation(head: str, tail: str) -> str:
    extra = tail.strip()
    if not extra:
        return head
    if extra.startswith("{") and _json_closed(extra) and not _json_closed(head):
        return extra
    overlap = min(len(head), len(extra), 800)
    for size in range(overlap, 7, -1):
        if head.endswith(extra[:size]):
            return head + extra[size:]
    return head + extra


def live_source(raw: str, field: str) -> str | None:
    """Best-effort source preview from a still-streaming JSON object."""
    marker = f'"{field}"'
    at = raw.find(marker)
    if at < 0:
        return None
    rest = raw[at + len(marker):].lstrip()
    if not rest.startswith(":"):
        return None
    rest = rest[1:].lstrip()
    if not rest.startswith('"'):
        return None
    out: list[str] = []
    escaped = False
    for ch in rest[1:]:
        if escaped:
            mapping = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "/": "/"}
            out.append(mapping.get(ch, ch))
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"':
            break
        out.append(ch)
    return "".join(out) if out else None


def _finalize_answer(parts: list[str], thoughts: list[str], *, on_delta=None) -> str:
    answer = "".join(parts)
    if _json_candidate(answer):
        return answer
    # Thinking models sometimes leave the JSON only in reasoning when the answer channel is empty.
    salvaged = _json_candidate("".join(thoughts))
    if salvaged:
        if on_delta:
            on_delta(salvaged)
        return salvaged
    return answer


def _collect(client, policy: Policy, system: str, user: str, usage: TokenUsage, *, json_object: bool,
             on_delta=None, on_think=None) -> tuple[str, str | None]:
    parts: list[str] = []
    thoughts: list[str] = []
    tokens = policy.max_output_tokens

    def publish() -> None:
        if on_delta:
            on_delta("".join(parts))

    def publish_think() -> None:
        if on_think:
            on_think("".join(thoughts))

    try:
        if policy.personal:
            for piece in chat_text(client, policy.model, tokens, system, user, usage, json_object=json_object):
                if thought := think_text(piece):
                    thoughts.append(thought)
                    publish_think()
                    continue
                if body := answer_text(piece):
                    parts.append(body)
                    publish()
            return _finalize_answer(parts, thoughts, on_delta=on_delta), None
        options = {}
        if json_object:
            options["text"] = {"format": {"type": "json_object"}}
        response = client.responses.create(
            model=policy.model, instructions=system, input=user,
            max_output_tokens=tokens, tools=[], store=False, **options,
        )
    except ChatStreamInterrupted as error:
        return _finalize_answer(parts, thoughts, on_delta=on_delta), error.reason
    text = response.output_text or ""
    if text and on_delta:
        on_delta(text)
    if response.status == "completed":
        return text, None
    detail = getattr(response, "incomplete_details", None)
    reason = getattr(detail, "reason", None) or response.status
    return text, "length" if reason == "max_output_tokens" else reason


def _complete(client, policy: Policy, system: str, user: str, usage: TokenUsage, *,
              on_delta=None, on_think=None) -> str:
    text, reason = _collect(
        client, policy, system, user, usage, json_object=True, on_delta=on_delta, on_think=on_think)
    for _ in range(_CONTINUE_ROUNDS):
        if reason != "length" or _json_closed(text):
            break
        # Without a JSON object started, continuation only burns more tokens on thinking.
        if "{" not in text:
            break
        extra, reason = _collect(
            client, policy, _CONTINUE_SYSTEM,
            "已输出内容的结尾如下，请只补后半段：\n" + text[-4000:],
            usage, json_object=False,
            on_delta=(lambda piece, head=text: on_delta(_append_continuation(head, piece))) if on_delta else None,
            on_think=on_think,
        )
        if not extra.strip():
            break
        text = _append_continuation(text, extra)
        if on_delta:
            on_delta(text)
    if reason not in {None, "stop"} and not (reason == "length" and _json_closed(text)):
        raise ChatStreamInterrupted(reason)
    return text


def _draft_callback(field: str, on_draft):
    if not on_draft:
        return None

    def publish(raw: str) -> None:
        on_draft(field.removesuffix("_source"), live_source(raw, field) or raw)

    return publish


def synthesize_generator(*, sessions, settings, owner_id: UUID, language: str, materials: dict,
                         machine_range: dict, task_id: UUID | None = None, on_phase=None,
                         on_draft=None, on_think=None) -> str:
    """Write only the generator; the caller keeps or fills the validator separately."""
    with sessions() as db:
        config = owner_config(db, owner_id)
        if config is None:
            raise WebError(409, "MODEL_CONFIG_MISSING", "请先在设置中配置个人模型，才能自动补齐生成器。")
        policy = Policy.from_revision(config, owner_id)
        config_id = config.id
    base = "\n\n".join([
        f"语言：{'C++ / testlib' if language == 'cpp' else 'Python'}",
        "【题面】\n" + _clip(str(materials.get("statement", "")), 8_000),
        "【输入说明】\n" + _clip(str(materials.get("input_description", "")), 3_000),
        "【输出说明】\n" + _clip(str(materials.get("output_description", "")), 3_000),
        "【标程】\n" + _clip(str(materials.get("standard_source", "")), 12_000),
        "【range.json】\n" + _clip(json.dumps(machine_range, ensure_ascii=False, indent=2), 6_000),
    ])
    try:
        with revision_client(sessions, config_id, owner_id, settings, task_id=task_id) as client:
            if on_phase:
                on_phase("generator")
            raw = _complete(
                client, policy, SYSTEM_GEN, base + "\n\n请直接返回生成器 JSON。", TokenUsage(),
                on_delta=_draft_callback("generator_source", on_draft), on_think=on_think,
            )
            if not raw.strip():
                raise WebError(502, "AUTO_PROGRAMS_EMPTY", "模型未返回生成器源码。")
            return _parse_source(raw, language, "generator_source")
    except ChatStreamInterrupted as error:
        raise WebError(502, "AUTO_PROGRAMS_INCOMPLETE", _stream_reason_message(error.reason, "生成器"),
                       retryable=error.reason in {None, "null"}) from error
    except WebError:
        raise
    except (ValueError, json.JSONDecodeError) as error:
        raise WebError(502, "AUTO_PROGRAMS_INVALID", f"自动补齐失败：{error}") from error


def synthesize_programs(*, sessions, settings, owner_id: UUID, language: str, materials: dict,
                        machine_range: dict, task_id: UUID | None = None, on_phase=None,
                        on_draft=None, on_think=None) -> tuple[str, str]:
    with sessions() as db:
        config = owner_config(db, owner_id)
        if config is None:
            raise WebError(409, "MODEL_CONFIG_MISSING", "请先在设置中配置个人模型，才能自动补齐生成器/校验器。")
        policy = Policy.from_revision(config, owner_id)
        config_id = config.id
    base = "\n\n".join([
        f"语言：{'C++ / testlib' if language == 'cpp' else 'Python'}",
        "【题面】\n" + _clip(str(materials.get("statement", "")), 8_000),
        "【输入说明】\n" + _clip(str(materials.get("input_description", "")), 3_000),
        "【输出说明】\n" + _clip(str(materials.get("output_description", "")), 3_000),
        "【标程】\n" + _clip(str(materials.get("standard_source", "")), 12_000),
        "【range.json】\n" + _clip(json.dumps(machine_range, ensure_ascii=False, indent=2), 6_000),
    ])
    usage = TokenUsage()
    stage = "生成器"
    try:
        with revision_client(sessions, config_id, owner_id, settings, task_id=task_id) as client:
            if on_phase:
                on_phase("generator")
            gen_raw = _complete(
                client, policy, SYSTEM_GEN, base + "\n\n请直接返回生成器 JSON。", usage,
                on_delta=_draft_callback("generator_source", on_draft), on_think=on_think,
            )
            if not gen_raw.strip():
                raise WebError(502, "AUTO_PROGRAMS_EMPTY", "模型未返回生成器源码。")
            generator = _parse_source(gen_raw, language, "generator_source")
            stage = "校验器"
            if on_phase:
                on_phase("validator")
            val_raw = _complete(
                client, policy, SYSTEM_VAL,
                base + "\n\n【已生成的生成器（供对齐读入顺序）】\n" + _clip(generator, 8_000)
                + "\n\n请直接返回校验器 JSON。",
                usage,
                on_delta=_draft_callback("validator_source", on_draft), on_think=on_think,
            )
            if not val_raw.strip():
                raise WebError(502, "AUTO_PROGRAMS_EMPTY", "模型未返回校验器源码。")
            validator = _parse_source(val_raw, language, "validator_source")
    except ChatStreamInterrupted as error:
        raise WebError(502, "AUTO_PROGRAMS_INCOMPLETE", _stream_reason_message(error.reason, stage),
                       retryable=error.reason in {None, "null"}) from error
    except WebError:
        raise
    except (ValueError, json.JSONDecodeError) as error:
        raise WebError(502, "AUTO_PROGRAMS_INVALID", f"自动补齐失败：{error}") from error
    return generator, validator


def synthesize_validator(*, sessions, settings, owner_id: UUID, language: str, materials: dict,
                         machine_range: dict, generator: str, task_id: UUID | None = None, on_phase=None,
                         on_draft=None, on_think=None) -> str:
    """Write only the validator, keeping the generator the caller already stored."""
    with sessions() as db:
        config = owner_config(db, owner_id)
        if config is None:
            raise WebError(409, "MODEL_CONFIG_MISSING", "请先在设置中配置个人模型，才能自动补齐校验器。")
        policy = Policy.from_revision(config, owner_id)
        config_id = config.id
    base = "\n\n".join([
        f"语言：{'C++ / testlib' if language == 'cpp' else 'Python'}",
        "【题面】\n" + _clip(str(materials.get("statement", "")), 8_000),
        "【输入说明】\n" + _clip(str(materials.get("input_description", "")), 3_000),
        "【输出说明】\n" + _clip(str(materials.get("output_description", "")), 3_000),
        "【标程】\n" + _clip(str(materials.get("standard_source", "")), 12_000),
        "【range.json】\n" + _clip(json.dumps(machine_range, ensure_ascii=False, indent=2), 6_000),
    ])
    user = (base + "\n\n【已生成的生成器（供对齐读入顺序）】\n" + _clip(generator, 8_000)
            + "\n\n请直接返回校验器 JSON。")
    try:
        with revision_client(sessions, config_id, owner_id, settings, task_id=task_id) as client:
            if on_phase:
                on_phase("validator")
            raw = _complete(
                client, policy, SYSTEM_VAL, user, TokenUsage(),
                on_delta=_draft_callback("validator_source", on_draft), on_think=on_think,
            )
            if not raw.strip():
                raise WebError(502, "AUTO_PROGRAMS_EMPTY", "模型未返回校验器源码。")
            return _parse_source(raw, language, "validator_source")
    except ChatStreamInterrupted as error:
        raise WebError(502, "AUTO_PROGRAMS_INCOMPLETE", _stream_reason_message(error.reason, "校验器"),
                       retryable=error.reason in {None, "null"}) from error
    except WebError:
        raise
    except (ValueError, json.JSONDecodeError) as error:
        raise WebError(502, "AUTO_PROGRAMS_INVALID", f"自动补齐失败：{error}") from error


def synthesize_checker(*, sessions, settings, owner_id: UUID, language: str, materials: dict,
                       machine_range: dict, task_id: UUID | None = None, on_phase=None,
                       on_draft=None, on_think=None, failure: str = "") -> str:
    """Write a special judge that accepts any spacing when the answer itself is right."""
    with sessions() as db:
        config = owner_config(db, owner_id)
        if config is None:
            raise WebError(409, "MODEL_CONFIG_MISSING", "请先在设置中配置个人模型，才能生成特殊判题。")
        policy = Policy.from_revision(config, owner_id)
        config_id = config.id
    user = "\n\n".join([
        f"语言：{'C++ / testlib' if language == 'cpp' else 'Python'}",
        "【题面】\n" + _clip(str(materials.get("statement", "")), 6_000),
        "【输出说明】\n" + _clip(str(materials.get("output_description", "")), 3_000),
        "【标程】\n" + _clip(str(materials.get("standard_source", "")), 8_000),
        "【range.json】\n" + _clip(json.dumps(machine_range, ensure_ascii=False, indent=2), 4_000),
        "请只返回特殊判题 JSON。空格和换行一律忽略。",
        ("【上次失败】\n" + _clip(failure, 4_000)) if failure.strip() else "",
    ])
    try:
        with revision_client(sessions, config_id, owner_id, settings, task_id=task_id) as client:
            if on_phase:
                on_phase("checker")
            raw = _complete(
                client, policy, SYSTEM_CHECKER, user, TokenUsage(),
                on_delta=_draft_callback("checker_source", on_draft), on_think=on_think,
            )
            if not raw.strip():
                raise WebError(502, "AUTO_PROGRAMS_EMPTY", "模型未返回特殊判题源码。")
            return _parse_source(raw, language, "checker_source")
    except ChatStreamInterrupted as error:
        raise WebError(502, "AUTO_PROGRAMS_INCOMPLETE", _stream_reason_message(error.reason, "特殊判题"),
                       retryable=error.reason in {None, "null"}) from error
    except WebError:
        raise
    except (ValueError, json.JSONDecodeError) as error:
        raise WebError(502, "AUTO_PROGRAMS_INVALID", f"特殊判题生成失败：{error}") from error


_TUNE_GEN = """用户已确认：只按失败日志微调生成器，不要改校验器，也不要改题面里的合法范围。
只返回一个 JSON 对象：{"generator_source":"..."}，值为完整源码，不要 Markdown。
对照失败日志对应的问题改；日志里的字段名、读到的值和输入片段以原文为准。日志里没有的部分保持原构造。只改生成器。stdout 仍然只打印输入。"""

_TUNE_VAL = """用户已确认：只按失败日志微调校验器，不要改生成器，也不要放宽范围或结构校验。
只返回一个 JSON 对象：{"validator_source":"..."}，值为完整源码，不要 Markdown。
对照失败日志对应的问题改；日志里的字段名、读到的值和输入片段以原文为准。日志里没有的问题不要顺手重写。只改校验器。只验合法性，不验空格和换行。若日志是 Unexpected white-space、readEoln 或 readSpace，这是空白误判，删掉这些检查。"""

SYSTEM_CHECKER = """你是 ACM 特殊判题程序作者。只判断选手输出的答案是否正确，不判断空格、换行、行数或排版。
最终对用户可见的回答必须是一个完整 JSON 对象：{"checker_source":"..."}，值为完整源码；不要 Markdown。
思考过程里的草稿不能代替这段可见 JSON。
C++ 必须先 #include "testlib.h"。main 第一句是 registerTestlibCmd(argc, argv);。
inf 是输入，ouf 是待检查的输出，ans 是标程输出，只作参考。用 ouf.readLong / ouf.readInt / ouf.readDouble / ouf.readToken 按空白读取，禁止 readEoln、readSpace 和 strict。
答案正确时 quitf(_ok, "ok")，错误时 quitf(_wa, "具体原因")。原因写清期望和读到的值。不要因为多一个空格、少一个换行或行末空格判错。
若题目有多个正确答案，检查这个输出是否为其中一个，不要要求与 ans 逐字节相同。
Python 从 sys.argv 读取输入文件、输出文件和标程答案文件，用 split() 取词，正确则 sys.exit(0)，错误则把原因打到 stderr 后 sys.exit(1)。不要 include testlib。"""


def tune_program(*, sessions, settings, owner_id: UUID, language: str, materials: dict,
                 machine_range: dict, target: str, failure: str, generator: str, validator: str,
                 task_id: UUID | None = None, on_phase=None, on_draft=None, on_think=None) -> tuple[str, str]:
    """Rewrite one side after the user agrees. The other side is returned unchanged."""
    if target not in {"generator", "validator"}:
        raise WebError(409, "GENERATION_NOT_TUNABLE", "只能微调生成器或校验器。")
    with sessions() as db:
        config = owner_config(db, owner_id)
        if config is None:
            raise WebError(409, "MODEL_CONFIG_MISSING", "请先在设置中配置个人模型，才能微调生成器/校验器。")
        policy = Policy.from_revision(config, owner_id)
        config_id = config.id
    field = "generator_source" if target == "generator" else "validator_source"
    current = generator if target == "generator" else validator
    system = SYSTEM_GEN + "\n" + _TUNE_GEN if target == "generator" else SYSTEM_VAL + "\n" + _TUNE_VAL
    user = "\n\n".join([
        f"语言：{'C++ / testlib' if language == 'cpp' else 'Python'}",
        "【失败日志】\n" + _clip(failure, 8_000),
        "【当前生成器】\n" + _clip(generator, 12_000),
        "【当前校验器】\n" + _clip(validator, 12_000),
        "【题面】\n" + _clip(str(materials.get("statement", "")), 4_000),
        "【输入说明】\n" + _clip(str(materials.get("input_description", "")), 2_000),
        "【标程】\n" + _clip(str(materials.get("standard_source", "")), 8_000),
        "【range.json】\n" + _clip(json.dumps(machine_range, ensure_ascii=False, indent=2), 4_000),
        f"请只重写{('生成器' if target == 'generator' else '校验器')}，并返回完整 JSON。当前这份是：\n" + _clip(current, 12_000),
    ])
    stage = "生成器" if target == "generator" else "校验器"
    try:
        with revision_client(sessions, config_id, owner_id, settings, task_id=task_id) as client:
            if on_phase:
                on_phase(target)
            raw = _complete(
                client, policy, system, user, TokenUsage(),
                on_delta=_draft_callback(field, on_draft), on_think=on_think,
            )
            if not raw.strip():
                raise WebError(502, "AUTO_PROGRAMS_EMPTY", f"模型未返回{stage}源码。")
            source = _parse_source(raw, language, field)
    except ChatStreamInterrupted as error:
        raise WebError(502, "AUTO_PROGRAMS_INCOMPLETE", _stream_reason_message(error.reason, stage),
                       retryable=False) from error
    except WebError:
        raise
    except (ValueError, json.JSONDecodeError) as error:
        raise WebError(502, "AUTO_PROGRAMS_INVALID", f"微调失败：{error}") from error
    if target == "generator":
        return source, validator
    return generator, source


SYSTEM_EXPLAIN = """你是造数调试助手。用户的生成器/校验器在沙盒打包时失败了。
根据失败日志与两侧源码，判断更可能改哪一侧，并给出可直接执行的修改说明。
只返回一个 JSON 对象，不要 Markdown：
{
  "side": "generator" | "validator" | "checker" | "standard" | "either",
  "title": "一句话结论",
  "summary": "两到三句说明日志含义与根因",
  "advice": "分点写出怎么改（面向会改代码的人）",
  "agent_prompt": "一段可直接粘贴给编程助手的中文指令，包含：改哪个文件、对照哪段日志、具体改法；不要要求它重写无关部分"
}
规则：
1. side 只能从日志证据判断；不确定时用 either。
2. 不要编造日志里没有的字段名、数值或行号。
3. 空白/readEoln/Unexpected white-space 类问题优先指向校验器。
4. 生成器退出码、编译失败、输出格式错乱优先指向生成器。
5. agent_prompt 要自洽完整，便于用户原样转给助手。"""


def explain_generation_failure(*, sessions, settings, owner_id: UUID, language: str,
                               failure: str, generator: str, validator: str,
                               materials: dict | None = None, task_id: UUID | None = None,
                               on_phase=None, on_think=None) -> dict | None:
    """Ask the personal model to turn a sandbox failure into actionable Chinese advice."""
    text = (failure or "").strip()
    if not text:
        return None
    with sessions() as db:
        config = owner_config(db, owner_id)
        if config is None:
            return None
        policy = Policy.from_revision(config, owner_id)
        config_id = config.id
    names = ("gen.cpp", "validator.cpp") if language == "cpp" else ("gen.py", "validate.py")
    user = "\n\n".join([
        f"语言：{'C++ / testlib' if language == 'cpp' else 'Python'}",
        f"生成器文件：{names[0]}",
        f"校验器文件：{names[1]}",
        "【失败日志】\n" + _clip(text, 8_000),
        "【生成器源码】\n" + _clip(generator, 10_000),
        "【校验器源码】\n" + _clip(validator, 10_000),
        "【输入说明】\n" + _clip(str((materials or {}).get("input_description", "")), 2_000),
        "请返回 JSON。",
    ])
    try:
        with revision_client(sessions, config_id, owner_id, settings, task_id=task_id) as client:
            if on_phase:
                on_phase("explain")
            raw = _complete(
                client, policy, SYSTEM_EXPLAIN, user, TokenUsage(),
                on_think=on_think,
            )
    except Exception:
        return None
    if not raw.strip():
        return None
    try:
        payload = json.loads(_FENCE.sub(r"\1", raw).strip() if "```" in raw else raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            return {
                "side": "either",
                "title": "打包失败，请对照日志修改",
                "summary": text[:400],
                "advice": raw.strip()[:4_000],
                "agent_prompt": (
                    f"请根据下列失败日志修改 {names[0]} / {names[1]}（优先改更可疑的一侧），"
                    f"不要改无关逻辑。\n\n失败日志：\n{text[:6_000]}"
                ),
            }
        try:
            payload = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            return None
    if not isinstance(payload, dict):
        return None
    side = str(payload.get("side") or "either").strip().lower()
    if side not in {"generator", "validator", "checker", "standard", "either"}:
        side = "either"
    title = str(payload.get("title") or "打包失败").strip()[:200]
    summary = str(payload.get("summary") or "").strip()[:2_000]
    advice = str(payload.get("advice") or "").strip()[:6_000]
    agent_prompt = str(payload.get("agent_prompt") or "").strip()[:8_000]
    if not (summary or advice or agent_prompt):
        return None
    if not agent_prompt:
        agent_prompt = (
            f"请修改{'生成器 ' + names[0] if side == 'generator' else '校验器 ' + names[1] if side == 'validator' else names[0] + ' / ' + names[1]}。"
            f"结论：{title}\n原因：{summary}\n改法：{advice}\n\n失败日志：\n{text[:6_000]}"
        )
    return {
        "side": side,
        "title": title or "打包失败",
        "summary": summary,
        "advice": advice,
        "agent_prompt": agent_prompt,
    }


def persist_programs(db: Session, run: Run, language: str, generator: str, validator: str) -> int:
    """Save filled programs as a new materials revision; return its number."""
    problem = db.get(Problem, run.problem_id, with_for_update=True)
    if problem is None or problem.owner_id != run.owner_id:
        raise WebError(404, "NOT_FOUND", "题目不存在。")
    if problem.current_revision >= 2_147_483_647:
        raise WebError(409, "VERSION_CONFLICT", "资料版本已达上限。")
    latest = db.get(ProblemRevision, (run.problem_id, problem.current_revision))
    if latest is None:
        raise WebError(409, "CHECKPOINT_INVALID", "题目资料缺失。")
    materials = {
        **latest.materials,
        "language": language,
        "generator_source": generator,
        "validator_source": validator,
    }
    Materials.model_validate(materials)
    problem.current_revision += 1
    snapshot = Materials.model_validate(materials).model_dump(mode="json")
    revision = ProblemRevision(
        problem_id=problem.id, number=problem.current_revision,
        materials=snapshot, digest=content_digest(snapshot),
    )
    db.add(revision)
    db.flush()
    return revision.number
