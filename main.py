"""CLI 入口。

用法：
    python main.py demo
    python main.py gen --problem problems/example --out out --zip data.zip
    python main.py gen-kit --kit generation-kit.zip --generator gen.py --validator validate.py --out result
    python main.py clean-jobs --keep-days 30
    python main.py check-config
    python main.py analyze-traces
    python main.py trace-job jobs/<job_id> --json
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

HELLO_PROMPT = """你是一个能调用工具的 Agent。
可用工具：
- write_file(path, content): 写文件
- read_file(path): 读文件
- finish(summary): 任务完成后调用，summary 简述结果

规则：
1. 完成任务必须调用 finish，不要只输出文字就停下。
2. 调用工具时参数要完整、合法。
3. 看到工具返回 ERROR 要修正后再继续。
"""


def cmd_demo():
    from agent import tools
    from agent.core import run
    from config.settings import validate_runtime

    validate_runtime(require_llm_key=True)
    task = (
        "当前工具工作目录为 out/。请写入相对路径 hello.txt，"
        "内容是 1 到 10 的求和结果（即 55），只写数字本身。"
        "完成后调用 finish。"
    )
    print("=== Hello Agent demo ===")
    print(f"任务: {task}\n")
    demo_schemas = [s for s in tools.TOOL_SCHEMAS if s["function"]["name"] in {"write_file", "read_file", "finish"}]
    with tools.job_context(Path("out")):
        result = run(task, verbose=True, system_prompt=HELLO_PROMPT, tool_schemas=demo_schemas)
    print(f"\n最终结果: {result}")


def cmd_gen(problem: str, out: str, zip_path: str, max_steps: int, verbose: bool):
    from pipeline import gen_data, pack

    problem_dir = Path(problem).resolve()
    range_file = problem_dir / "range.json"
    range_json = gen_data.normalize_range_json(json.loads(range_file.read_text(encoding="utf-8-sig")))
    errors = gen_data.validate_range_json(range_json)
    if errors:
        raise ValueError("range.json 无效：" + "；".join(errors))
    std_cmd = range_json.get("std_cmd")
    if not isinstance(std_cmd, str) or not std_cmd.strip():
        raise ValueError("range.json 缺少标程命令 std_cmd")

    binaries = [problem_dir / gen_data._exe(name) for name in ("gen", "validator")]
    python_pair = all((problem_dir / name).is_file() for name in ("gen.py", "validate.py"))
    if python_pair and not any(path.exists() for path in binaries):
        print("使用已有 gen.py 和 validate.py，逐组校验后运行标程。")
    else:
        from agent import tools
        from agent.core import is_failure_summary, run
        from agent.prompts.core import BASE_GEN_RULES_CORE, BASE_VAL_RULES, COMMON_CORE, MATERIALS_SCOPE, WRITE_CONTENT_GATE
        from config.settings import validate_runtime
        from runners.agent import CODER_TOOL_SCHEMAS

        validate_runtime(require_llm_key=True)
        tools.set_context(str(problem_dir), std_cmd)
        system = "\n\n".join((COMMON_CORE, MATERIALS_SCOPE, WRITE_CONTENT_GATE, BASE_GEN_RULES_CORE, BASE_VAL_RULES))
        task = (
            "读取题目目录中的题面或标程，按已有 range.json 写出 gen.cpp 和 validator.cpp。"
            "用 write_gen 和 write_validate 编译，生成器接收 --seed、--type、--index、--count。"
            "覆盖每个 edge_cases 与 random；run_self_check 通过后单独调用 finish。\n"
            + json.dumps(range_json, ensure_ascii=False, indent=2)
        )
        summary = run(task, max_steps=max_steps, verbose=verbose, system_prompt=system,
                      tool_schemas=CODER_TOOL_SCHEMAS, write_check_discipline=True)
        if is_failure_summary(summary) or summary.startswith("预算用尽"):
            raise RuntimeError(summary)
        missing = [path.name for path in binaries if not path.is_file()]
        if missing:
            raise RuntimeError("缺少已编译程序：" + "、".join(missing))

    output = Path(out)
    archive = Path(zip_path)
    output.mkdir(parents=True, exist_ok=True)
    archive.parent.mkdir(parents=True, exist_ok=True)
    # Generate into an empty directory so previous cases cannot satisfy this run.
    with tempfile.TemporaryDirectory(dir=output) as temp_cases, tempfile.TemporaryDirectory(dir=archive.parent) as temp_zip:
        stage = Path(temp_cases)
        stats = gen_data.generate(range_json, str(problem_dir), temp_cases, verbose=verbose, reuse_existing=False)
        if stats["bad"] or stats["ok"] != range_json["count"]:
            detail = (stats.get("failures") or [{}])[0].get("error", "")
            raise RuntimeError(f"批量生成仅完成 {stats['ok']}/{range_json['count']} 组。{detail}")
        cases = [stage / f"{number}.{suffix}" for number in range(1, range_json["count"] + 1) for suffix in ("in", "out")]
        if set(stage.iterdir()) != set(cases) or not all(case.is_file() for case in cases):
            raise RuntimeError("批跑目录中的输入输出与请求组数不符")
        if archive.resolve() in {(output / case.name).resolve() for case in cases}:
            raise ValueError("ZIP 路径与测例路径冲突")
        packed = Path(pack.pack(temp_cases, str(Path(temp_zip) / "data.zip")))
        for case in cases:
            case.replace(output / case.name)
        packed.replace(archive)
    print(f"=== 打包完成: {archive} ===")
    print(f"组数={stats['ok']}/{stats['count']} 合法率={stats['valid_rate']:.0%} 耗时={stats['elapsed_s']}s")


def cmd_clean_jobs(keep_days: int | None, max_keep: int | None, dry_run: bool):
    from storage.job_store import clean_jobs, format_bytes

    result = clean_jobs(keep_days=keep_days, max_keep=max_keep, dry_run=dry_run)
    prefix = "[dry-run] " if dry_run else ""
    print(
        f"{prefix}清理完成: 删除 {len(result['removed'])} 个 job，"
        f"保留 {result['kept']} 个，释放 {format_bytes(result['bytes_freed'])}"
        f"（keep_days={result['keep_days']}, max_keep={result['max_keep']}）"
    )
    if result["removed"]:
        for name in result["removed"][:30]:
            print(f"  - {name}")
        if len(result["removed"]) > 30:
            print(f"  … 另有 {len(result['removed']) - 30} 个")


def cmd_check_config():
    from config.settings import get_settings, validate_runtime

    try:
        s = validate_runtime(require_llm_key=True)
    except ValueError as e:
        print(f"ERROR: {e}")
        sys.exit(1)
    print("配置校验通过:")
    print(f"  LLM_MODEL={s.llm_model}")
    print(f"  LLM_BASE_URL={s.llm_base_url or '(default)'}")
    print(f"  LLM_MAX_TOKENS={s.llm_max_tokens}")
    print(f"  LLM_MAX_TOTAL_TOKENS={s.llm_max_total_tokens or '(unlimited)'}")
    print(f"  LLM_RETRY_MAX={s.llm_retry_max}")
    print(f"  SERVER={s.server_host}:{s.server_port}")
    print(f"  JOB_RETENTION_DAYS={s.job_retention_days}")
    print(f"  embedding_configured={bool((s.embedding_api_key or '').strip())}")


def cmd_analyze_traces(jobs_dirs: list[str], top: int, as_json: bool):
    from agent.trace_analyze import analyze_traces, format_report, report_to_dict

    # Windows 控制台默认 GBK 时避免中文汇总乱码
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    roots = [Path(p) for p in jobs_dirs] if jobs_dirs else None
    report = analyze_traces(roots)
    if as_json:
        print(json.dumps(report_to_dict(report), ensure_ascii=False, indent=2))
    else:
        print(format_report(report, top=top))


def main():
    parser = argparse.ArgumentParser(description="ACM 出数据智能体")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("demo", help="跑第一周 hello demo")
    sub.add_parser("tool-contracts", help="以 JSON 输出本地 Agent 工具的公开参数和返回类型")
    sub.add_parser("check-config", help="启动前校验 .env / LLM 配置")

    g = sub.add_parser("gen", help="按题目 range.json 编译生成器、校验并打包测试数据")
    g.add_argument("--problem", default="problems/example", help="题目目录（含 range.json / std）")
    g.add_argument("--out", default="out", help="测例输出目录")
    g.add_argument("--zip", default="data.zip", help="最终 zip 路径")
    g.add_argument("--max-steps", type=int, default=30, help="Agent 最大循环步数")
    g.add_argument("--quiet", action="store_true", help="少打印")
    g.add_argument("--trace-dir", type=Path, help="把本次生成的调用记录写入指定目录")

    k = sub.add_parser("gen-kit", help="用已批准的 Web 方案和本机程序生成数据包",
                       description="在本机执行包内标程及指定的生成器、校验器。仅使用你信任的程序与工具包。")
    k.add_argument("--kit", type=Path, required=True, help="工作台下载的 generation-kit ZIP")
    k.add_argument("--generator", type=Path, required=True, help="本机生成器源码 (.py 或 .cpp)")
    k.add_argument("--validator", type=Path, required=True, help="本机输入校验器源码 (.py 或 .cpp)")
    k.add_argument("--out", type=Path, required=True, help="新结果目录，存放 data.zip 和 report.json")
    k.add_argument("--trace-dir", type=Path, help="在结果目录外保存与原 Web 运行关联的本地调用链")

    c = sub.add_parser("clean-jobs", help="清理过期 jobs/ 目录（释放磁盘）")
    c.add_argument(
        "--keep-days",
        type=int,
        default=None,
        help="保留最近 N 天（默认读 JOB_RETENTION_DAYS，通常 30）",
    )
    c.add_argument(
        "--max-keep",
        type=int,
        default=None,
        help="最多保留 N 个目录（0/不设表示不按数量裁剪）",
    )
    c.add_argument("--dry-run", action="store_true", help="只列出将删除的目录，不实际删除")

    a = sub.add_parser(
        "analyze-traces",
        help="汇总 agent_trace.jsonl：工具失败 / 题型 token / nudge 空转",
    )
    a.add_argument(
        "--jobs-dir",
        action="append",
        default=[],
        dest="jobs_dirs",
        help="jobs 根目录（可多次；默认 jobs/ 与 gui/jobs/）",
    )
    a.add_argument("--top", type=int, default=15, help="各排行显示条数")
    a.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")

    trace = sub.add_parser("trace-job", help="按父子层级查看单个 job 的本地调用记录")
    trace.add_argument("path", type=Path, help="job 目录或 call_chain.jsonl 文件")
    trace.add_argument("--json", action="store_true", dest="as_json", help="输出含父子标识和耗时的 JSON")
    trace.add_argument("--errors-only", action="store_true", help="只显示失败调用和所属的上级调用")

    args = parser.parse_args()
    if args.cmd == "tool-contracts":
        from agent.tools import tool_contracts

        print(json.dumps(tool_contracts(), ensure_ascii=True, indent=2))
    elif args.cmd == "demo":
        cmd_demo()
    elif args.cmd == "gen":
        try:
            gen_args = (args.problem, args.out, args.zip, args.max_steps, not args.quiet)
            if args.trace_dir is None:
                cmd_gen(*gen_args)
            else:
                from agent import call_chain
                from agent.trace import trace_context

                with trace_context(path=args.trace_dir / "agent_trace.jsonl"), call_chain.span("cli.gen"):
                    cmd_gen(*gen_args)
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"生成失败：{error}\n")
    elif args.cmd == "gen-kit":
        from pipeline.generation_kit import run_generation_kit

        try:
            result = run_generation_kit(args.kit, args.generator, args.validator, args.out, trace_dir=args.trace_dir)
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"生成失败：{error}\n")
        print(f"已生成 {result / 'data.zip'}，逐组校验记录见 {result / 'report.json'}")
    elif args.cmd == "clean-jobs":
        cmd_clean_jobs(args.keep_days, args.max_keep, args.dry_run)
    elif args.cmd == "check-config":
        cmd_check_config()
    elif args.cmd == "trace-job":
        from agent.chain_report import format_chain, read_chain

        try:
            report = read_chain(args.path, errors_only=args.errors_only)
        except (ValueError, OSError) as error:
            parser.exit(1, f"读取调用链失败：{error}\n")
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.as_json else format_chain(report))
    elif args.cmd == "analyze-traces":
        cmd_analyze_traces(args.jobs_dirs, args.top, args.as_json)


if __name__ == "__main__":
    main()
