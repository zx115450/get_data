import hashlib
import json
import shutil
import zipfile

import pytest

from pipeline.kit_execution import generate_local


GENERATOR = """import argparse, json, os, sys
parser = argparse.ArgumentParser()
for flag in ('seed', 'type', 'index', 'count'):
    parser.add_argument('--' + flag, required=True)
args = parser.parse_args()
spec = json.load(open('range.json', encoding='utf-8'))
assert int(args.count) == spec['count']
assert args.seed == args.index
print(os.environ['GET_DATA_CATEGORY'], args.type, args.index)
"""
VALIDATOR = """import os, sys
category, kind, index = sys.stdin.buffer.read().split()
assert category.decode() == os.environ['GET_DATA_CATEGORY']
assert index.isdigit()
"""


@pytest.fixture
def request_args(tmp_path):
    generator = tmp_path / "可信 generator.py"
    generator.write_text(GENERATOR, encoding="utf-8")
    validator = tmp_path / "validator.py"
    validator.write_text(VALIDATOR, encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    return dict(standard_source="import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read()[::-1])",
                language="python", generator=generator, validator=validator, work_dir=work,
                machine_range=dict(count=15, constraints={"n": {"type": "int", "min": 0, "max": 99}},
                                   edge_cases=["zeros", "maximal"], special_constraints=[]),
                allocations=[{"category": "small", "count": 2}, {"category": "boundary", "count": 5},
                             {"category": "random", "count": 7}, {"category": "stress", "count": 1}])


def test_confirmed_allocation_and_raw_bytes(request_args):
    result = generate_local(**request_args)
    json.dumps(result)
    assert result["count"] == result["validated_inputs"] == result["standard_outputs"] == 15
    assert result["unique_inputs"] == 15
    assert result["category_counts"] == {"small": 2, "boundary": 5, "random": 7, "stress": 1}
    assert result["requested_types"] == {"small": 2, "zeros": 3, "maximal": 2, "random": 7, "stress": 1}
    for role in ("generator", "validator"):
        assert result[f"{role}_sha256"] == hashlib.sha256(request_args[role].read_bytes()).hexdigest()
    with zipfile.ZipFile(request_args["work_dir"] / "data.zip") as archive:
        assert len(archive.namelist()) == 30
        for index, case in enumerate(result["cases"]):
            assert case["index"] == case["seed"] == index
            assert case["file_number"] == index + 1
            assert case["input_validated"] and case["standard_completed"]
            data = archive.read(f"{index + 1}.in")
            answer = archive.read(f"{index + 1}.out")
            assert data.split() == [case["category"].encode(), case["type"].encode(), str(index).encode()]
            assert answer == data[::-1]
            assert case["duplicate_of"] is None
            for name, content in (("input", data), ("output", answer)):
                assert case[f"{name}_bytes"] == len(content)
                assert case[f"{name}_sha256"] == hashlib.sha256(content).hexdigest()


@pytest.mark.parametrize(("change", "message"), [
    ("generator", "第 3 组.*生成器"),
    ("validator", "第 1 组.*校验器"),
    ("standard", "第 1 组.*标程"),
    ("timeout", "生成器 超时"),
])
def test_failure_never_publishes(request_args, change, message):
    if change == "generator":
        request_args["generator"].write_text(
            GENERATOR + "if args.type == 'zeros': sys.exit(2)\n", encoding="utf-8")
    elif change == "validator":
        request_args["validator"].write_text("raise SystemExit(7)", encoding="utf-8")
    elif change == "standard":
        request_args["standard_source"] = "raise SystemExit(12)"
    else:
        # Local generation floors the generator at 30s and the solution at 120s,
        # so a contest time_limit_ms of 50ms must not kill the standard program.
        request_args["generator"].write_text("import time\ntime.sleep(31)\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match=message):
        generate_local(**request_args)
    assert not list(request_args["work_dir"].iterdir())


def test_rejects_inconsistent_plan_and_embedded_commands(request_args):
    request_args["machine_range"]["std_cmd"] = "custom command"
    with pytest.raises(ValueError, match="std_cmd"):
        generate_local(**request_args)
    del request_args["machine_range"]["std_cmd"]
    request_args["allocations"] = [{"category": "random", "count": 15}]
    with pytest.raises(ValueError, match="boundary"):
        generate_local(**request_args)
    assert not list(request_args["work_dir"].iterdir())


@pytest.mark.skipif(not shutil.which("g++"), reason="g++ unavailable")
def test_cpp_standard_generator_and_validator(request_args, tmp_path):
    generator = tmp_path / "gen.cpp"
    generator.write_bytes(b'#include <cstdio>\nint main(){std::puts("42");}\n')
    validator = tmp_path / "val.cpp"
    validator.write_bytes(b'#include <cstdio>\nint main(){int n;return std::scanf("%d",&n)!=1 || n!=42;}\n')
    request_args.update(standard_source='#include <cstdio>\nint main(){int n;std::scanf("%d",&n);std::printf("%d",2*n);}',
                        language="cpp", generator=generator, validator=validator)
    result = generate_local(**request_args)
    assert result["unique_inputs"] == 1
    assert [case["duplicate_of"] for case in result["cases"]] == [None] + [1] * 14
    with zipfile.ZipFile(request_args["work_dir"] / "data.zip") as archive:
        assert archive.read("15.in").split() == [b"42"]
        assert archive.read("15.out") == b"84"
