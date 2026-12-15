"""批量生成 .in / .out，再打包成 zip。

这一步不调 LLM：Agent 交付 gen.cpp/validator.cpp（testlib，已编译成二进制）后，
本脚本接管，按 seed 循环跑 gen → validator → std，写出测例对。
也兼容旧的 Python gen.py/validate.py（找不到二进制时回退）。
"""
import concurrent.futures
import json
import os
import re
import sys
import threading
import time
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

from agent import call_chain
from sandbox.run import EXIT_MEMORY, is_stack_overflow, parse_memory_limit_mb, safe_run
from utils.runtime_paths import is_frozen


def _exe(base: str) -> str:
    return base + (".exe" if os.name == "nt" else "")


# 约束极值边界命名：禁止裸写 k_min / nmax；须 edge_k_min / edge_nmax
_BARE_EXTREME_UNDERSCORE = re.compile(r"^([A-Za-z][A-Za-z0-9]*)_(min|max)$")
_BARE_EXTREME_GLUED = re.compile(r"^([A-Za-z][A-Za-z0-9]*?)(min|max)$", re.IGNORECASE)
_DEFAULT_EXTREME_VARS = frozenset({
    "n", "m", "k", "t", "q", "w", "h", "r", "c", "x", "y",
    "sum_n", "sum_m", "sum_q",
})


# constraints 规范形态：{"type": "int"|"long"|"double"|"string", "min": …, "max": …}
# double 必填 decimals（小数位数，非负整数）。旧写法 [min,max] 视为 int，由 normalize 升级。
CONSTRAINT_TYPES = frozenset({"int", "long", "double", "string"})
_CONSTRAINT_TYPE_ALIASES = {
    "int": "int",
    "integer": "int",
    "i32": "int",
    "long": "long",
    "int64": "long",
    "ll": "long",
    "longlong": "long",
    "long_long": "long",
    "double": "double",
    "float": "double",
    "real": "double",
    "string": "string",
    "str": "string",
    "bigint": "string",
    "biginteger": "string",
    "bignum": "string",
}
_MAX_DECIMALS = 18


def _is_int_like(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _is_number_like(x) -> bool:
    if isinstance(x, bool):
        return False
    return isinstance(x, (int, float))


def normalize_constraint_type(raw) -> str | None:
    """别名 → 规范 type；无法识别返回 None。"""
    if raw is None:
        return None
    key = str(raw).strip().lower().replace(" ", "_").replace("-", "_")
    return _CONSTRAINT_TYPE_ALIASES.get(key)


def parse_constraint_entry(value):
    """解析单条 constraint，返回 (spec_dict|None, error|None)。

    接受：
      - [min, max] → 视为 int
      - {"type", "min", "max"}；double 须 decimals
    """
    if isinstance(value, (list, tuple)) and len(value) == 2:
        lo, hi = value[0], value[1]
        if not (_is_int_like(lo) and _is_int_like(hi)):
            return None, "旧写法 [min,max] 的两端必须是整数（请改用带 type 的对象）"
        if lo > hi:
            return None, f"min>max：[{lo}, {hi}]"
        return {"type": "int", "min": int(lo), "max": int(hi)}, None

    if not isinstance(value, dict):
        return None, "必须是 [min,max] 或 {type,min,max[,decimals]}"

    typ = normalize_constraint_type(value.get("type"))
    if typ is None:
        # 无 type 但有 min/max：默认 int（兼容半成品）
        if "min" in value and "max" in value and value.get("type") in (None, ""):
            typ = "int"
        else:
            return None, (
                f"type 必须是 {sorted(CONSTRAINT_TYPES)} 之一"
                f"（可用 float→double、int64→long、bigint→string），当前为 {value.get('type')!r}"
            )

    lo, hi = value.get("min"), value.get("max")
    if typ in ("int", "long"):
        if not (_is_int_like(lo) and _is_int_like(hi)):
            return None, f"type={typ} 时 min/max 必须是整数，当前 min={lo!r} max={hi!r}"
        lo_n, hi_n = int(lo), int(hi)
    elif typ == "double":
        if not (_is_number_like(lo) and _is_number_like(hi)):
            return None, f"type=double 时 min/max 必须是数字，当前 min={lo!r} max={hi!r}"
        lo_n, hi_n = float(lo), float(hi)
        # 整值用 int 写出，避免 1.0 噪音；非整保持 float
        if _is_int_like(lo) or (isinstance(lo, float) and lo.is_integer()):
            lo_n = int(lo)
        if _is_int_like(hi) or (isinstance(hi, float) and hi.is_integer()):
            hi_n = int(hi)
    else:  # string：min/max 表示长度（或大整数位数）
        if not (_is_int_like(lo) and _is_int_like(hi)):
            return None, f"type=string 时 min/max 为长度下/上界且须为整数，当前 min={lo!r} max={hi!r}"
        lo_n, hi_n = int(lo), int(hi)
        if lo_n < 0:
            return None, f"type=string 时 min（长度）不能为负，当前 {lo_n}"

    if lo_n > hi_n:
        return None, f"min>max：min={lo_n} max={hi_n}"

    spec: dict = {"type": typ, "min": lo_n, "max": hi_n}
    if typ == "double":
        dec = value.get("decimals", value.get("decimal_places", value.get("precision")))
        if dec is None:
            return None, "type=double 必须声明 decimals（小数位数，非负整数）"
        if not _is_int_like(dec) or int(dec) < 0 or int(dec) > _MAX_DECIMALS:
            return None, (
                f"decimals 须为 0..{_MAX_DECIMALS} 的整数，当前为 {dec!r}"
            )
        spec["decimals"] = int(dec)
    return spec, None


def constraint_bounds(value) -> tuple | None:
    """取出 (min, max)；无法解析返回 None。"""
    spec, err = parse_constraint_entry(value)
    if err or not spec:
        return None
    return spec["min"], spec["max"]


def constraint_type_of(value) -> str | None:
    """取出规范 type；无法解析返回 None。"""
    spec, err = parse_constraint_entry(value)
    if err or not spec:
        return None
    return spec.get("type")


def suggest_edge_prefixed_extreme(name: str, constraints=None) -> str | None:
    """若 edge 名像约束极值却无 edge_ 前缀，返回建议名（如 k_min → edge_k_min）；否则 None。

    结构名（chain / disconnected / path）不受影响。
    """
    if not isinstance(name, str) or not name or name.startswith("edge_"):
        return None
    keys = set(_DEFAULT_EXTREME_VARS)
    if isinstance(constraints, dict):
        keys |= {str(k).lower() for k in constraints}

    m = _BARE_EXTREME_UNDERSCORE.fullmatch(name)
    if m:
        var, bound = m.group(1), m.group(2)
        if var.lower() in keys:
            return f"edge_{var}_{bound}"

    m2 = _BARE_EXTREME_GLUED.fullmatch(name)
    if m2:
        var, bound = m2.group(1), m2.group(2).lower()
        if var.lower() in keys:
            return f"edge_{var}{bound}"
    return None


def _is_special_type(typ: str) -> bool:
    t = (typ or "").strip()
    return t == "special_samples" or t.startswith("special:")


def _gen_cmd(work: Path, typ: str = "") -> list[str]:
    """优先用编译好的 gen 二进制，否则回退 python gen.py。

    若 typ 为 special_samples / special:<id> 且存在 gen_special 二进制，则使用 gen_special。
    """
    if _is_special_type(typ) and (work / _exe("gen_special")).exists():
        return [str((work / _exe("gen_special")).resolve())]
    if (work / _exe("gen")).exists():
        return [str((work / _exe("gen")).resolve())]
    if (work / "gen.py").exists():
        return ["python" if is_frozen() else sys.executable, str((work / "gen.py").resolve())]
    raise FileNotFoundError(f"缺少 {work / _exe('gen')} 或 {work / 'gen.py'}")


def _validator_cmd(work: Path) -> list[str]:
    """优先用编译好的 validator 二进制，否则回退 python validate.py。"""
    if (work / _exe("validator")).exists():
        return [str((work / _exe("validator")).resolve())]
    if (work / "validate.py").exists():
        return ["python" if is_frozen() else sys.executable, str((work / "validate.py").resolve())]
    raise FileNotFoundError(f"缺少 {work / _exe('validator')} 或 {work / 'validate.py'}")


# range.json 里的 edge_cases 名直接作为 gen.py 的 --type 取值（Agent 自定义）。
# 系统会自动给非边界组补 "random"，所以 edge_cases 里不需要写 random。


def validate_range_json(rj) -> list:
    """校验 range.json 结构，返回错误信息列表（空列表表示合法）。

    要求字段：
      - count: 正整数
      - constraints: dict（各变量 -> {type,min,max[,decimals]}；兼容旧 [min,max]）
      - edge_cases: 字符串列表（每个是 gen.py --type 能接受的取值）
    可选字段：
      - std_cmd（后端会强制注入）
      - time_limit_ms、memory_limit_mb（正整数；缺省由 normalize 补为 5000 / 8192）
      - special_constraints: 字符串列表，题面里提取出的特殊结构约束
        （如 "图是 DAG"、"图必须存在哈密顿路径"）。缺省视为 []。
    """
    errs = []
    if not isinstance(rj, dict):
        return ["range.json 顶层不是 JSON 对象"]

    count = rj.get("count")
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        errs.append(f"count 必须是正整数，当前为 {count!r}")
    elif count < MIN_REGULAR_COUNT:
        errs.append(f"count 不得小于 {MIN_REGULAR_COUNT}，当前为 {count}")

    cons = rj.get("constraints")
    if not isinstance(cons, dict) or not cons:
        errs.append(
            "constraints 必须是非空对象（变量名 -> "
            "{type,min,max}；double 须 decimals；兼容旧 [min,max]）"
        )
    elif isinstance(cons, dict):
        for k, v in cons.items():
            spec, err = parse_constraint_entry(v)
            if err:
                errs.append(f"constraints['{k}'] {err}，当前为 {v!r}")

    ec = rj.get("edge_cases")
    if ec is None:
        errs.append("缺少 edge_cases（边界类型列表，可为空数组 []）")
    elif not isinstance(ec, list) or not all(isinstance(e, str) and e for e in ec):
        errs.append("edge_cases 必须是字符串数组（每个非空）")
    elif isinstance(ec, list):
        # 约束极值名必须带 edge_ 前缀（禁止裸写 k_min / nmax），避免 gen 分支误加前缀
        cons = rj.get("constraints") if isinstance(rj.get("constraints"), dict) else {}
        for name in ec:
            if not isinstance(name, str):
                continue
            sug = suggest_edge_prefixed_extreme(name, cons)
            if sug:
                errs.append(
                    f"edge_cases 名 {name!r} 像约束极值却无 edge_ 前缀；"
                    f"请改用 {sug!r}（结构名如 chain/disconnected 可不带前缀；"
                    f"gen 的 type 分支须与最终名字逐字符一致）"
                )

    # special_constraints 是 range_agent 提取的特殊结构约束清单，可选字段。
    # 只校验类型（字符串数组），不校验内容是否与题面一致（那是 LLM 的责任）。
    sc = rj.get("special_constraints")
    if sc is not None and not isinstance(sc, list):
        errs.append(f"special_constraints 必须是字符串数组或 null，当前为 {type(sc).__name__}")
    elif isinstance(sc, list):
        for s in sc:
            if not isinstance(s, str) or not s.strip():
                errs.append(f"special_constraints 每条必须是非空字符串，当前含 {s!r}")
                break

    # 特殊样例描述与数量：可选字段，启用时 count 必须包含这些样例
    ssd = rj.get("special_samples_desc")
    ssc = rj.get("special_samples_count")
    if ssd is not None:
        if not isinstance(ssd, str) or not ssd.strip():
            errs.append("special_samples_desc 若提供必须是非空字符串")
    if ssc is not None:
        if isinstance(ssc, bool) or not isinstance(ssc, int) or ssc <= 0:
            errs.append(f"special_samples_count 必须是正整数，当前为 {ssc!r}")
    if (ssd or "").strip() and isinstance(ssc, int) and ssc > 0:
        need = ssc + MIN_REGULAR_COUNT
        if not isinstance(count, int) or isinstance(count, bool) or count < need:
            errs.append(
                f"启用特殊样例时 count 必须 >= special_samples_count + {MIN_REGULAR_COUNT}（常规下限），"
                f"当前 count={count} special_samples_count={ssc}"
            )

    ml = rj.get("memory_limit_mb")
    if ml is not None:
        if isinstance(ml, bool) or not isinstance(ml, int) or ml <= 0:
            errs.append(f"memory_limit_mb 必须是正整数（MB），当前为 {ml!r}")

    tl = rj.get("time_limit_ms")
    if tl is not None:
        if isinstance(tl, bool) or not isinstance(tl, int) or tl <= 0:
            errs.append(f"time_limit_ms 必须是正整数（毫秒），当前为 {tl!r}")

    # 'random' 由系统自动补，Agent 若写进 edge_cases 会在 normalize 时剥掉，这里不报错

    return errs


# 仅在多测（constraints 含 T/t）时才有意义的边界名；无 T 时 normalize 会剔除
_MULTI_T_ONLY_EDGES = frozenset({
    "edge_T1", "edge_Tmax", "edge_t1", "edge_tmax",
    "edge_T_min", "edge_T_max", "edge_t_min", "edge_t_max",
    "big_T_small_n", "small_T_big_n", "max_tests", "min_tests",
})


def _constraints_have_multi_t(constraints) -> bool:
    """constraints 是否声明多测组数 T/t。"""
    if not isinstance(constraints, dict):
        return False
    for k in constraints:
        if str(k).strip().lower() == "t":
            return True
    return False


# 未写时限/内存时的默认（与 GUI / Range 提示一致）
DEFAULT_TIME_LIMIT_MS = 5000
# Contestants may still declare smaller limits; local kit generation raises this further at runtime.
DEFAULT_MEMORY_LIMIT_MB = 8192
# 常规样例数：由 Range/Agent 自定，不得低于此下限；缺省/非法时回落为此值
MIN_REGULAR_COUNT = 15
DEFAULT_REGULAR_COUNT = MIN_REGULAR_COUNT


def _clamp_regular_count(value) -> int:
    """把 count 规范为正整数且 >= MIN_REGULAR_COUNT。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_REGULAR_COUNT
    if isinstance(value, bool) or n <= 0:
        return DEFAULT_REGULAR_COUNT
    return max(MIN_REGULAR_COUNT, n)


def infer_regular_count(rj: dict | None) -> int:
    """从 range.json 推断【常规】样例数（总 count 减去已计入的特殊组）。

    Range Agent 写出的 count 是常规数；叠加特殊方案后 count 变为总数。
    复用/再挖特殊方案前必须先剥掉特殊组，避免把总数再当常规数叠加一次。
    """
    if not isinstance(rj, dict):
        return DEFAULT_REGULAR_COUNT
    total = _clamp_regular_count(rj.get("count"))
    special = 0
    schemes = rj.get("special_schemes")
    if isinstance(schemes, list) and schemes:
        for s in schemes:
            if not isinstance(s, dict):
                continue
            if s.get("selected") is False:
                continue
            try:
                n = int(s.get("samples_per_scheme") or 1)
            except (TypeError, ValueError):
                n = 1
            special += max(1, n)
    else:
        try:
            special = int(rj.get("special_samples_count") or 0)
        except (TypeError, ValueError):
            special = 0
        if isinstance(rj.get("special_samples_count"), bool):
            special = 0
    if special > 0 and total > special:
        return _clamp_regular_count(total - special)
    return total


def normalize_range_json(rj: dict) -> dict:
    """清洗 range.json：去掉 edge_cases 里的 'random'（系统会自动补），去重保序；count 缺省补下限。

    若启用特殊样例（special_samples_desc 非空），确保 count 至少为 special_samples_count + 1。
    无多测 T 时剔除 edge_T1 / edge_Tmax 等仅多测边界。
    缺省补 time_limit_ms=5000、memory_limit_mb=8192。
    constraints：旧 [min,max] 与半成品对象升级为 {type,min,max[,decimals]}。
    """
    if not isinstance(rj, dict):
        return rj
    if "count" not in rj or rj.get("count") in (None, 0):
        rj["count"] = DEFAULT_REGULAR_COUNT
    else:
        rj["count"] = _clamp_regular_count(rj.get("count"))
    ec = rj.get("edge_cases")
    if isinstance(ec, list):
        seen = set()
        cleaned = []
        drop_multi_t = not _constraints_have_multi_t(rj.get("constraints"))
        for e in ec:
            if not isinstance(e, str) or not e or e == "random" or e == "special_samples":
                continue
            if drop_multi_t and e in _MULTI_T_ONLY_EDGES:
                continue
            if e not in seen:
                seen.add(e)
                cleaned.append(e)
        rj["edge_cases"] = cleaned

    # constraints：升级为带 type 的对象；无法解析的条目原样保留，交给 validate 报错
    cons = rj.get("constraints")
    if isinstance(cons, dict) and cons:
        new_cons = {}
        for k, v in cons.items():
            spec, err = parse_constraint_entry(v)
            new_cons[k] = spec if spec and not err else v
        rj["constraints"] = new_cons

    # 时限 / 内存：缺省或非法时用默认 5s / 1024MB
    tl = rj.get("time_limit_ms")
    try:
        tl_i = int(tl) if tl is not None and not isinstance(tl, bool) else 0
    except (TypeError, ValueError):
        tl_i = 0
    if tl_i <= 0:
        rj["time_limit_ms"] = DEFAULT_TIME_LIMIT_MS

    ml = rj.get("memory_limit_mb")
    try:
        ml_i = int(ml) if ml is not None and not isinstance(ml, bool) else 0
    except (TypeError, ValueError):
        ml_i = 0
    if ml_i <= 0:
        rj["memory_limit_mb"] = DEFAULT_MEMORY_LIMIT_MB

    # LLM 常写 "special_samples_desc": "" / null；有键却为空会过不了 validate，直接删掉
    ssd = rj.get("special_samples_desc")
    if ssd is None or (isinstance(ssd, str) and not ssd.strip()):
        rj.pop("special_samples_desc", None)

    # 特殊样例：有 schemes 时按选中方案重算 count；否则兼容旧字段
    schemes = rj.get("special_schemes")
    if isinstance(schemes, list) and schemes:
        sched = _selected_scheme_schedule(rj)
        ssc = sum(n for _, n in sched)
        rj["special_samples_count"] = ssc
        # 尽量保留常规数：从当前 count 反推常规，再抬到下限
        regular = max(MIN_REGULAR_COUNT, int(rj.get("count") or DEFAULT_REGULAR_COUNT) - int(ssc or 0))
        if regular + ssc != rj.get("count"):
            # 仅当 special 变化导致不一致时校正
            if int(rj.get("count") or 0) < ssc + MIN_REGULAR_COUNT:
                rj["count"] = regular + ssc
    else:
        ssd = rj.get("special_samples_desc")
        ssc = rj.get("special_samples_count")
        if (ssd or "").strip():
            if not isinstance(ssc, int) or isinstance(ssc, bool) or ssc <= 0:
                rj["special_samples_count"] = 1
                ssc = 1
            if rj["count"] < ssc + MIN_REGULAR_COUNT:
                rj["count"] = ssc + max(MIN_REGULAR_COUNT, int(rj.get("count") or MIN_REGULAR_COUNT))
    return rj


def _selected_scheme_schedule(range_json: dict) -> list[tuple[str, int]]:
    """返回 [(scheme_id, samples_per_scheme), ...] 仅含选中方案。

    若存在 special_schemes 字段（即使全未选中），以该列表为准，不再回退旧 desc。
    """
    if not isinstance(range_json, dict):
        return []
    schemes = range_json.get("special_schemes")
    if isinstance(schemes, list):
        out: list[tuple[str, int]] = []
        for s in schemes:
            if not isinstance(s, dict) or s.get("selected", True) is False:
                continue
            sid = str(s.get("id") or "").strip() or "special"
            try:
                n = int(s.get("samples_per_scheme") or 1)
            except (TypeError, ValueError):
                n = 5
            out.append((sid, max(1, n)))
        return out
    # 兼容旧字段：无 schemes 时整块 special 用 special_samples
    try:
        sc = int(range_json.get("special_samples_count") or 0)
    except (TypeError, ValueError):
        sc = 0
    if sc > 0 and (range_json.get("special_samples_desc") or "").strip():
        return [("", sc)]
    return []


def special_enabled(range_json: dict) -> bool:
    """range.json 是否启用特殊样例（有选中方案或旧字段 desc+count）。"""
    return bool(_selected_scheme_schedule(range_json))


def random_indices(count: int, edge_count: int, special_count: int = 0) -> range:
    """Zero-based batch slots after leading edges and before trailing special cases."""
    stop = max(0, count - max(0, special_count))
    start = min(edge_count, max(0, stop - 1))
    return range(start, stop)


def pick_type(i: int, count: int, edge_cases: list, special_count: int = 0,
              scheme_schedule: list[tuple[str, int]] | None = None) -> str:
    """前几组按顺序覆盖边界类型，最后 special 组按方案调度，其余 random。

    scheme_schedule: [(scheme_id, n_samples), ...]；scheme_id 空则 type=special_samples。
    """
    edge_cases = list(edge_cases or [])
    special_count = max(0, int(special_count or 0))
    if scheme_schedule:
        special_count = sum(n for _, n in scheme_schedule)
    # 除去特殊样例后，至少保留 1 个 random 组
    if i < random_indices(count, len(edge_cases), special_count).start:
        return edge_cases[i]
    if i >= count - special_count:
        local = i - (count - special_count)
        if scheme_schedule:
            acc = 0
            for sid, n in scheme_schedule:
                if local < acc + n:
                    return f"special:{sid}" if sid else "special_samples"
                acc += n
            sid, _ = scheme_schedule[-1]
            return f"special:{sid}" if sid else "special_samples"
        return "special_samples"
    return "random"


def generate(range_json: dict, work_dir: str, out_dir: str, verbose: bool = True,
             reuse_existing: bool = True,
             skip_special: bool = False,
             only_special: bool = False) -> dict:
    """按 range.json 批量生成测例，返回统计信息。

    reuse_existing=True 时：若 out_dir 已有成对的 {i}.in/{i}.out，则跳过该组，
    只补缺失组。这样父任务里已通过 gen→validate→std 的合法测例可以复用。
    skip_special=True：跳过最后 special_samples_count 组（留给 SpecialCoder 之后补）。
    only_special=True：只生成最后 special_samples_count 组。
    """
    with call_chain.span("batch.generate") as batch_span:
        stats = _generate(range_json, work_dir, out_dir, verbose, reuse_existing, skip_special, only_special)
        for key in ("count", "ok", "bad", "reused"):
            batch_span.set_attribute(key, stats[key])
        if stats["bad"]:
            batch_span.set_status_error()
        return stats


def _generate(range_json, work_dir, out_dir, verbose, reuse_existing, skip_special, only_special):
    if skip_special and only_special:
        raise ValueError("skip_special 与 only_special 不能同时为 True")

    range_json = normalize_range_json(dict(range_json))  # 拷贝后再洗，避免改调用方
    errs = validate_range_json(range_json)
    if errs:
        raise ValueError("range.json 不合法:\n" + "\n".join(f"  - {e}" for e in errs))

    work = Path(work_dir)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    validator_cmd = _validator_cmd(work)
    std_cmd = range_json["std_cmd"]
    count = range_json["count"]
    edge_cases = range_json.get("edge_cases", [])
    scheme_schedule = _selected_scheme_schedule(range_json) if special_enabled(range_json) else []
    special_count = sum(n for _, n in scheme_schedule) if scheme_schedule else int(
        range_json.get("special_samples_count") or 0
    )
    if scheme_schedule:
        range_json["special_samples_count"] = special_count
    if not special_enabled(range_json):
        special_count = 0
        scheme_schedule = []
        skip_special = False
        only_special = False
    # gen 单独硬限 5s：超过即视为算法不达标（O(n^2) 枚举等），直接判该组失败，
    # 不让慢生成器拖垮整批；validate/std 仍按 range.json 的 time_limit_ms。
    gen_timeout_s = 5
    other_timeout_s = max(range_json.get("time_limit_ms", 1000) / 1000, 1)
    mem_mb = parse_memory_limit_mb(range_json)
    if verbose and mem_mb:
        print(f"memory_limit_mb={mem_mb}（作用于 gen / validator / std）")

    # 已存在的成对测例（1-based）可直接复用
    existing_pairs: set[int] = set()
    if reuse_existing:
        for i in range(1, count + 1):
            if (out / f"{i}.in").is_file() and (out / f"{i}.out").is_file():
                existing_pairs.add(i)
                if verbose:
                    print(f"[{i}/{count}] REUSE existing .in/.out")

    ok = len(existing_pairs)
    bad = 0
    reused = len(existing_pairs)
    t0 = time.perf_counter()
    max_retries = 3  # 同类型失败后最多重试几次

    # 同一脚本可按 --type 解析参数。只在本批记录成功运行过的旧接口。
    legacy_modes: set[tuple[tuple[str, ...], str]] = set()
    mode_lock = threading.Lock()

    def run_generator(typ: str, seed: int, index: int):
        command = _gen_cmd(work, typ)
        basic = [*command, "--seed", str(seed), "--type", typ]
        indexed = [*basic, "--index", str(index), "--count", str(count)]
        limits = dict(timeout=gen_timeout_s, cwd=str(work), memory_limit_mb=mem_mb)
        if len(command) == 1:  # 编译后的生成器使用完整参数。
            return safe_run(indexed, **limits)

        key = (tuple(command), typ)
        with mode_lock:
            legacy = key in legacy_modes
        short_result = None
        if legacy:
            short_result = safe_run(basic, **limits)
            if short_result[0] == 0:
                return short_result

        result = safe_run(indexed, **limits)
        rc, _, err = result
        rejection = f": error: unrecognized arguments: --index {index} --count {count}"
        if rc == 2 and err.startswith("usage:") and any(line.endswith(rejection) for line in err.splitlines()):
            if short_result is not None:
                return short_result
            short_result = safe_run(basic, **limits)
            if short_result[0] == 0:
                with mode_lock:
                    legacy_modes.add(key)
            return short_result
        if legacy and rc == 0:
            with mode_lock:
                legacy_modes.discard(key)
        return result

    def _gen_one(i: int, typ: str, fallback_types: list[str]):
        """生成第 i 组测例（含重试 + 降级类型），返回 (i, success, inp, ans, error_log, input_preview)。"""
        types_to_try = [typ] + [t for t in fallback_types if t and t != typ]
        error_log = []
        input_preview = ""
        for try_typ in types_to_try:
            last_error = ""
            for attempt in range(max_retries + 1):
                # 重试时换 seed，避免命中同一个随机坏点；index/count 仍保持当前组号
                seed = i + attempt * count
                rc, inp, err = run_generator(try_typ, seed, i)
                if rc != 0:
                    if rc == 124:
                        last_error = (
                            f"gen TIMEOUT after {gen_timeout_s}s type={try_typ}: "
                            f"算法太慢（疑似 O(n^2) 枚举/预建大池子），需重写 gen.cpp"
                        )
                    elif rc == EXIT_MEMORY:
                        last_error = (
                            f"gen MEMORY_LIMIT ({mem_mb} MB) type={try_typ}: "
                            f"生成器内存超限，请降低规模或优化 gen.cpp"
                        )
                    else:
                        last_error = f"gen FAILED type={try_typ}: {err.strip()}"
                    if verbose:
                        print(f"[{i+1}/{count}] attempt {attempt+1}/{max_retries+1} {last_error}")
                    continue
                # 空输入保留真正空文件；非空再统一补末尾换行
                if not (inp or "").strip():
                    inp = ""
                else:
                    inp = inp.rstrip("\n") + "\n"

                rc, _, err = safe_run(
                    validator_cmd,
                    stdin=inp,
                    timeout=other_timeout_s,
                    cwd=str(work),
                    memory_limit_mb=mem_mb,
                )
                if rc != 0:
                    if rc == EXIT_MEMORY:
                        last_error = f"validate MEMORY_LIMIT ({mem_mb} MB) type={try_typ}"
                    elif is_stack_overflow(rc):
                        last_error = (
                            f"validate STACK_OVERFLOW type={try_typ}: "
                            "递归过深；请用并查集/BFS 重写 validator 或加大栈后重编"
                        )
                    else:
                        last_error = f"validate FAILED type={try_typ}: {err.strip()}"
                    if not input_preview:
                        input_preview = inp[:800]
                    if verbose:
                        print(f"[{i+1}/{count}] attempt {attempt+1}/{max_retries+1} {last_error}")
                    continue

                # 特殊样例：若有 check_special 则验 must_hold
                check_exe = work / _exe("check_special")
                if _is_special_type(try_typ) and check_exe.is_file():
                    rc, _, err = safe_run(
                        [str(check_exe.resolve())],
                        stdin=inp,
                        timeout=other_timeout_s,
                        cwd=str(work),
                        memory_limit_mb=mem_mb,
                    )
                    if rc != 0:
                        if rc == EXIT_MEMORY:
                            last_error = (
                                f"property_check MEMORY_LIMIT ({mem_mb} MB) type={try_typ}"
                            )
                        else:
                            last_error = (
                                f"property_check FAILED type={try_typ}: "
                                f"{(err or '').strip()[:300]}"
                            )
                        if not input_preview:
                            input_preview = inp[:800]
                        if verbose:
                            print(
                                f"[{i+1}/{count}] attempt {attempt+1}/{max_retries+1} "
                                f"{last_error}"
                            )
                        continue

                rc, ans, err = safe_run(
                    std_cmd,
                    stdin=inp,
                    timeout=other_timeout_s,
                    memory_limit_mb=mem_mb,
                )
                if rc != 0:
                    if rc == EXIT_MEMORY:
                        last_error = (
                            f"std MEMORY_LIMIT ({mem_mb} MB) type={try_typ}: "
                            f"标程超内存（检查数据规模或标程复杂度）"
                        )
                    else:
                        last_error = f"std FAILED type={try_typ}: {err.strip()}"
                    if not input_preview:
                        input_preview = inp[:800]
                    if verbose:
                        print(f"[{i+1}/{count}] attempt {attempt+1}/{max_retries+1} {last_error}")
                    continue

                if try_typ != typ:
                    if verbose:
                        print(f"[{i+1}/{count}] 降级成功：原类型 {typ} -> {try_typ} OK")
                if verbose:
                    print(f"[{i+1}/{count}] OK type={try_typ} in={len(inp)}B ans={len(ans)}B")
                return (i, True, inp, ans, "", "")

            error_log.append(f"type={try_typ} 在 {max_retries+1} 次尝试后失败: {last_error}")
            if verbose:
                print(f"[{i+1}/{count}] GIVE UP type={try_typ}")

        return (i, False, "", "", "\n".join(error_log), input_preview)

    # 只生成缺失组；可按阶段限制常规 / 特殊
    def _in_scope(i: int) -> bool:
        is_special_slot = special_count > 0 and i >= count - special_count
        if skip_special and is_special_slot:
            return False
        if only_special and not is_special_slot:
            return False
        return True

    def _run_slot(i):
        typ = pick_type(i, count, edge_cases, special_count, scheme_schedule)
        # 特殊组不能用 random 降级冒充特殊约束。
        fallback = [] if _is_special_type(typ) else ["random"] + [e for e in edge_cases[:3] if e != typ]
        with call_chain.span("batch.case", index=i + 1) as case:
            result = _gen_one(i, typ, fallback)
            if not result[1]:
                case.set_status_error()
            return result

    failures = []
    remaining = (i for i in range(count) if (i + 1) not in existing_pairs and _in_scope(i))
    initial = list(islice(remaining, min(8, os.cpu_count() or 1)))
    if initial:
        with TemporaryDirectory(prefix=".batch-", dir=out) as staging, \
                concurrent.futures.ThreadPoolExecutor(max_workers=len(initial)) as executor:
            staged_input = Path(staging) / "next.in"
            staged_answer = Path(staging) / "next.out"
            pending = {executor.submit(call_chain.capture(_run_slot), i) for i in initial}
            while pending:
                done, pending = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
                while done:
                    i, success, inp, ans, err, preview = done.pop().result()
                    if success:
                        staged_input.write_text(inp, encoding="utf-8")
                        staged_answer.write_text(ans, encoding="utf-8")
                        # 清除旧答案后再替换输入。写盘中断时，续跑不会复用新旧混对。
                        answer = out / f"{i+1}.out"
                        answer.unlink(missing_ok=True)
                        staged_input.replace(out / f"{i+1}.in")
                        staged_answer.replace(answer)
                        ok += 1
                    else:
                        bad += 1
                        failures.append({
                            "index": i + 1,
                            "planned_type": pick_type(i, count, edge_cases, special_count, scheme_schedule),
                            "error": err,
                            "input_preview": preview,
                        })
                    del inp, ans  # 释放本组的大文本，再给空出的槽位提交任务。
                    next_index = next(remaining, None)
                    if next_index is not None:
                        pending.add(executor.submit(call_chain.capture(_run_slot), next_index))
        failures.sort(key=lambda failure: failure["index"])

    elapsed = time.perf_counter() - t0
    # 统计已落盘测例体积（含复用组）
    in_bytes = 0
    out_bytes = 0
    for i in range(1, count + 1):
        ip = out / f"{i}.in"
        op = out / f"{i}.out"
        try:
            if ip.is_file():
                in_bytes += ip.stat().st_size
            if op.is_file():
                out_bytes += op.stat().st_size
        except OSError:
            pass
    return {
        "count": count,
        "ok": ok,
        "bad": bad,
        "reused": reused,
        "valid_rate": ok / count if count else 0,
        "elapsed_s": round(elapsed, 2),
        "failures": failures,
        "in_bytes": in_bytes,
        "out_bytes": out_bytes,
        "total_bytes": in_bytes + out_bytes,
    }
