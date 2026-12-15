import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile

import pytest

from pipeline.generation_kit import _read_kit, build_generation_kit, run_generation_kit
from utils.run_trace import run_traceparent


@pytest.fixture
def kit_args():
    spec = {"count": 15, "constraints": {"n": {"type": "int", "min": 1, "max": 20}},
            "edge_cases": ["edge_n_min", "edge_n_max"], "special_constraints": []}
    return dict(
        run_id="69808b82-149a-4952-8919-f763cf877da6", input_revision=2, plan_revision=3,
        goal="按边界、小规模、随机、大规模分配 15 组数据",
        materials={"language": "python", "statement": "给定 n 个整数，求和。1 <= n <= 20。",
                   "standard_source": "n = int(input())\nprint(sum(map(int, input().split())))\n"},
        machine_range=spec,
        plan={"total_files": 15, "allocations": [{"category": "small", "count": 3},
              {"category": "boundary", "count": 2}, {"category": "random", "count": 8},
              {"category": "stress", "count": 2}], "comparison": "tokens", "note": "正负数混合",
              "machine_range": spec, "range_evidence": {"n": {"field": "statement", "quote": "1 <= n <= 20"}}},
    )


def test_local_kit_preserves_goal_evidence_and_the_submitted_text(kit_args):
    quote = "1 <= n <= 20"
    kit_args["goal"] = f"经澄清，输入合法范围为 {quote}。"
    kit_args["materials"]["statement"] = "给定 n 个整数，求和。"
    kit_args["plan"]["range_evidence"] = {"n": {"field": "goal", "quote": quote}}
    payload = build_generation_kit(**kit_args)
    _, _, plan = _read_kit(payload)
    assert plan.range_evidence["n"].field == "goal" and plan.range_evidence["n"].quote == quote
    with ZipFile(io.BytesIO(payload)) as archive:
        assert json.loads(archive.read("problem.json"))["goal"] == kit_args["goal"]


@pytest.mark.parametrize("tracing", [False, True])
def test_download_to_cli_zip_and_report(tmp_path, kit_args, tracing):
    payload = build_generation_kit(**kit_args)
    assert build_generation_kit(**kit_args) == payload
    kit = tmp_path / "generation-kit.zip"
    kit.write_bytes(payload)
    generator = tmp_path / "gen.py"
    generator.write_text(
        "import argparse, json, random\n"
        "p = argparse.ArgumentParser()\n"
        "for key in ['seed', 'type', 'index', 'count']: p.add_argument('--' + key)\n"
        "a = p.parse_args()\nr = random.Random(int(a.seed))\n"
        "with open('range.json', encoding='utf-8') as f: bounds = json.load(f)['constraints']['n']\n"
        "lo, hi = bounds['min'], bounds['max']\n"
        "sizes = {'edge_n_min': lo, 'edge_n_max': hi, 'stress': hi, 'small': min(3, hi)}\n"
        "n = sizes.get(a.type, r.randint(lo, hi))\nprint(n)\nprint(*(r.randint(-50, 50) for _ in range(n)))\n",
        encoding="utf-8",
    )
    validator = tmp_path / "validate.py"
    validator.write_text(
        "import sys\nn, *values = map(int, sys.stdin.buffer.read().split())\n"
        "raise SystemExit(0 if 1 <= n <= 20 and len(values) == n else 1)\n", encoding="utf-8",
    )
    output = tmp_path / "result"
    cli = Path(__file__).resolve().parents[1] / "main.py"
    trace_dir = tmp_path / "traces"
    flags = ["--trace-dir", str(trace_dir)] if tracing else []
    result = subprocess.run([sys.executable, str(cli), "gen-kit", "--kit", str(kit), "--out", str(output),
                             "--generator", str(generator), "--validator", str(validator), *flags], cwd=tmp_path,
                            capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr
    report = json.loads((output / "report.json").read_bytes())
    assert (report["run_id"], report["input_revision"], report["plan_revision"]) == (kit_args["run_id"], 2, 3)
    assert report["kit_sha256"] == hashlib.sha256(payload).hexdigest()
    assert {"trace_id", "traceparent", "span_id"}.isdisjoint(report)
    if tracing:
        from agent.chain_report import read_chain

        trace, = read_chain(trace_dir)["traces"]
        _, trace_id, web_root, _ = run_traceparent(UUID(kit_args["run_id"])).split("-")
        root, prepare, *cases = trace["spans"]
        assert trace["trace_id"] == trace_id and root["parent_span_id"] == web_root
        assert root["name"] == "cli.gen_kit" and root["attributes"] == {"input_revision": 2, "plan_revision": 3}
        assert prepare["name"] == "kit.prepare" and prepare["parent_span_id"] == root["span_id"]
        assert [case["attributes"]["index"] for case in cases] == list(range(1, 16))
        assert all(case["name"] == "batch.case" and case["parent_span_id"] == root["span_id"] and case["status"] == "OK"
                   for case in cases)
    else:
        assert not trace_dir.exists()
    assert report["data_sha256"] == hashlib.sha256((output / "data.zip").read_bytes()).hexdigest()
    assert report["count"] == report["validated_inputs"] == report["standard_outputs"] == 15
    assert report["category_counts"] == {"small": 3, "boundary": 2, "random": 8, "stress": 2}
    with ZipFile(output / "data.zip") as data:
        assert len(data.namelist()) == 30
        for case in report["cases"]:
            number = case["file_number"]
            n, *values = map(int, data.read(f"{number}.in").split())
            assert n == len(values)
            assert int(data.read(f"{number}.out")) == sum(values)
            if case["type"] == "edge_n_min":
                assert n == 1
            elif case["type"] in ("edge_n_max", "stress"):
                assert n == 20
    with pytest.raises(ValueError, match="输出目录已存在"):
        run_generation_kit(kit, generator, validator, output)


@pytest.mark.parametrize("corruption", ["source", "unknown_file", "wrong_format", "not_zip"])
def test_invalid_archive_rejected_before_execution(tmp_path, kit_args, corruption):
    kit = tmp_path / "generation-kit.zip"
    with ZipFile(io.BytesIO(build_generation_kit(**kit_args))) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    if corruption == "source":
        entries["std.py"] += b"# modified"
    elif corruption == "unknown_file":
        entries["../other.py"] = b""
    elif corruption == "wrong_format":
        entries["manifest.json"] = b'{"format":"future"}'
    with ZipFile(kit, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    if corruption == "not_zip":
        kit.write_bytes(b"not a zip")
    trace_dir = tmp_path / "trace"
    with pytest.raises(ValueError, match="工具包"):
        run_generation_kit(kit, tmp_path / "missing.py", tmp_path / "missing.py", tmp_path / "out", trace_dir=trace_dir)
    failed, = [json.loads(line) for line in (trace_dir / "call_chain.jsonl").read_text(encoding="utf-8").splitlines()]
    assert failed["name"] == "cli.gen_kit" and failed["status"] == "ERROR" and failed["parent_span_id"] is None
    assert failed["trace_id"] != UUID(kit_args["run_id"]).hex
    assert not (tmp_path / "out").exists()


def test_failed_validator_stays_on_web_trace_without_publishing_output_or_diagnostics(tmp_path, kit_args):
    from agent.chain_report import read_chain

    kit = tmp_path / "kit.zip"
    kit.write_bytes(build_generation_kit(**kit_args))
    gen = tmp_path / "gen.py"
    gen.write_text("print(1)\n", encoding="utf-8")
    validator = tmp_path / "validator.py"
    validator.write_text("raise SystemExit('private-validator-diagnostic')\n", encoding="utf-8")
    output = tmp_path / "out"
    with pytest.raises(ValueError, match="链路目录"):
        run_generation_kit(kit, gen, validator, output, trace_dir=output / "trace")
    trace_dir = tmp_path / "trace"
    with pytest.raises(RuntimeError, match="private-validator-diagnostic"):
        run_generation_kit(kit, gen, validator, output, trace_dir=trace_dir)
    assert not output.exists()
    assert "private-validator-diagnostic" not in (trace_dir / "call_chain.jsonl").read_text(encoding="utf-8")
    trace, = read_chain(trace_dir, errors_only=True)["traces"]
    root, failed = trace["spans"]
    _, trace_id, web_root, _ = run_traceparent(UUID(kit_args["run_id"])).split("-")
    assert trace["trace_id"] == trace_id and root["parent_span_id"] == web_root and root["status"] == "ERROR"
    assert failed["parent_span_id"] == root["span_id"] and failed["status"] == "ERROR"
    assert failed["attributes"] == {"index": 1, "phase": "validator"}
