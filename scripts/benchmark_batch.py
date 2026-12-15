"""Measure pipeline.gen_data.generate with synthetic tools or the real sum example.

From the repo root: python scripts/benchmark_batch.py [--baseline path/to/old_gen_data.py]
Add --example to run problems/example's generator, validator and reference solution.
Both modes time generate(), including output writes. Only the synthetic mode traces
Python heap usage. Hashing, imports, worker startup and cleanup are outside the timer.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import importlib.util
import json
import multiprocessing
import os
from pathlib import Path
import shutil
from statistics import median
import sys
import tempfile
from threading import Lock
import time
import tracemalloc


ROOT = Path(__file__).resolve().parents[1]
CURRENT = ROOT / "pipeline" / "gen_data.py"


def measure(source: Path, count: int, kib: int, temp_dir: Path | None, example: bool) -> dict:
    # Both snapshots use the current checkout's supporting modules.
    sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("pipeline.benchmark_target", source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    with tempfile.TemporaryDirectory(dir=temp_dir) as directory:
        work = Path(directory).resolve()
        if example:
            return measure_example(module, work)
        return measure_synthetic(module, work, count, kib)


def measure_example(module, work: Path) -> dict:
    problem = shutil.copytree(ROOT / "problems/example", work / "problems/example")
    config = json.loads((problem / "range.json").read_text(encoding="utf-8"))
    run = module.safe_run
    calls = Counter()
    lock = Lock()

    def counted_run(command, *args, **kwargs):
        if command == config["std_cmd"]:
            stage = "std"
        elif str(problem / "gen.py") in command:
            stage = "gen"
        elif str(problem / "validate.py") in command:
            stage = "validate"
        else:
            raise ValueError(f"Unexpected example command: {command}")
        result = run(command, *args, **kwargs)
        with lock:
            calls[f"{stage}(rc={result[0]})"] += 1
        return result

    module.safe_run = counted_run
    out = work / "out"
    prior = Path.cwd()
    try:
        # The unmodified fixture invokes std.py relative to its repository root.
        os.chdir(work)
        start = time.perf_counter()
        stats = module.generate(config, str(problem), str(out), verbose=False, reuse_existing=False)
        elapsed = time.perf_counter() - start
    finally:
        os.chdir(prior)

    if (stats["count"], stats["ok"], stats["bad"], stats["reused"]) != (30, 30, 0, 0):
        raise ValueError(f"Expected 30 newly generated pairs: {stats}")
    manifest = {}
    for index in range(1, 31):
        inp, ans = (out / f"{index}.in").read_bytes(), (out / f"{index}.out").read_bytes()
        n, *values = map(int, inp.split())
        if not (n == len(values) and 1 <= n <= 100_000 and all(-10**9 <= v <= 10**9 for v in values)):
            raise ValueError(f"Case {index} violates the example input contract")
        if int(ans) != sum(values):
            raise ValueError(f"Incorrect sum for case {index}")
        manifest[f"{index}.in"] = hashlib.sha256(inp).hexdigest()
        manifest[f"{index}.out"] = hashlib.sha256(ans).hexdigest()
    if set(manifest) != {p.name for p in out.iterdir()}:
        raise ValueError("Unexpected files alongside example outputs")
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("ascii")).hexdigest()
    stats.pop("elapsed_s")
    return {"elapsed": elapsed, "stats": stats, "sha256": digest, "calls": dict(sorted(calls.items()))}


def measure_synthetic(module, work: Path, count: int, kib: int) -> dict:
    failed_ids = {3, count - 1}  # 1-based; exercise retries, fallback and failure ordering.
    payload_size = kib * 1024

    def synthetic_tool(command, stdin=None, **kwargs):
        if "--index" in command:
            index = int(command[command.index("--index") + 1])
            kind = command[command.index("--type") + 1]
            seed = command[command.index("--seed") + 1]
            prefix = f"{index + 1} {kind} {seed} "
            return 0, prefix.ljust(payload_size - 1, "7") + "\n", ""
        case_id = int(stdin[:stdin.index(" ")])
        if command == ["reference"]:
            return 0, str(case_id).ljust(payload_size - 1, "9") + "\n", ""
        if Path(command[-1]).name == "validate.py":
            if case_id in failed_ids:
                return 1, "", "rejected synthetic input"
            return 0, "", ""
        raise AssertionError(f"Unexpected tool invocation: {command}")

    module.safe_run = synthetic_tool
    config = {"count": count, "edge_cases": ["edge_n1", "edge_nmax"],
              "constraints": {"n": [1, count]}, "std_cmd": ["reference"]}
    (work / "gen.py").touch()
    (work / "validate.py").touch()
    out = work / "out"
    tracemalloc.start()
    start = time.perf_counter()
    stats = module.generate(config, str(work), str(out), verbose=False)
    elapsed = time.perf_counter() - start
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    if [failure["index"] for failure in stats["failures"]] != sorted(failed_ids):
        raise ValueError("Unexpected failure IDs or order")
    expected = {f"{i}.{ext}" for i in range(1, count + 1) if i not in failed_ids
                for ext in ("in", "out")}
    if {p.name for p in out.iterdir()} != expected:
        raise ValueError("Missing or unexpected numbered output files")
    digest = hashlib.sha256()
    for name in sorted(expected):
        digest.update(name.encode("ascii") + b"\0")
        digest.update(hashlib.sha256((out / name).read_bytes()).digest())
    stats.pop("elapsed_s")
    return {"elapsed": elapsed, "peak": peak, "stats": stats, "sha256": digest.hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="Compare an earlier gen_data.py that accepts argv commands")
    parser.add_argument("--example", action="store_true", help="Run and verify all 30 problems/example cases")
    parser.add_argument("--count", type=int, default=128, help="Synthetic case count")
    parser.add_argument("--kib", type=int, default=256, help="KiB per synthetic input and answer")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--tmp-dir", type=Path, help="Existing directory for temporary output")
    args = parser.parse_args()
    if args.baseline is not None and not args.baseline.is_file():
        parser.error("Baseline module not found")
    if args.count < 15 or args.kib < 1 or args.rounds < 1:
        parser.error("Supply count >= 15, kib >= 1 and rounds >= 1")

    sources = {"baseline": args.baseline.resolve()} if args.baseline is not None else {}
    sources["current"] = CURRENT
    samples = {label: [] for label in sources}
    reference = None
    # One task per fresh interpreter; alternate order to reduce filesystem cache bias.
    with multiprocessing.get_context("spawn").Pool(1, maxtasksperchild=1) as pool:
        for trial in range(args.rounds):
            for label in (sources if trial % 2 == 0 else reversed(sources)):
                result = pool.apply(measure, (sources[label], args.count, args.kib, args.tmp_dir, args.example))
                evidence = result["stats"], result["sha256"]
                if reference is not None and evidence != reference:
                    raise ValueError(f"Statistics or output SHA-256 differs for {label}, trial {trial + 1}")
                reference = evidence
                samples[label].append(result)
                detail = json.dumps(result["calls"]) if args.example else f"{result['peak'] / 2**20:.2f} MiB"
                print(f"{label:8} trial {trial + 1}: {detail}, {result['elapsed']:.3f} s", flush=True)

    for label, trials in samples.items():
        memory = "" if args.example else f"{median(t['peak'] for t in trials) / 2**20:.2f} MiB, "
        print(f"{label:8} median: {memory}{median(t['elapsed'] for t in trials):.3f} s")
    stats, fingerprint = reference
    print(f"Matched {stats['ok']} pairs, {stats['bad']} failures, {stats['total_bytes']} bytes. "
          f"Numbered output SHA-256: {fingerprint}")


if __name__ == "__main__":
    main()
