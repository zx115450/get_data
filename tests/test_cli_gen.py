import json
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

from main import cmd_gen
from pipeline import gen_data


@pytest.fixture
def problem(tmp_path):
    work = tmp_path / "problem with spaces"
    work.mkdir()
    (work / "std.py").write_text("print(int(input()) ** 2)\n", encoding="utf-8")
    spec = {"count": 15, "constraints": {"n": [1, 15]}, "edge_cases": [],
            "std_cmd": f'"{sys.executable}" "{work / "std.py"}"'}
    (work / "range.json").write_text(json.dumps(spec), encoding="utf-8")
    return work


def _assert_cases(archive):
    with ZipFile(archive) as data:
        assert len(data.namelist()) == 30
        for n in range(1, 16):
            assert int(data.read(f"{n}.in")) == n
            assert int(data.read(f"{n}.out")) == n * n


@pytest.mark.parametrize("old_cli", [True, False])
def test_existing_python_pair_without_model_or_stale_files(problem, tmp_path, old_cli, monkeypatch):
    from agent import core

    monkeypatch.setattr(core, "run", lambda *args, **kwargs: pytest.fail("unexpected model step"))
    extra_args = "" if old_cli else 'p.add_argument("--index", required=True)\np.add_argument("--count", required=True)\n'
    (problem / "gen.py").write_text(
        'import argparse\np=argparse.ArgumentParser()\np.add_argument("--seed")\np.add_argument("--type")\n'
        + extra_args + 'print(int(p.parse_args().seed) + 1)\n', encoding="utf-8")
    (problem / "validate.py").write_text("raise SystemExit(0 if 1 <= int(input()) <= 15 else 1)", encoding="utf-8")
    output = tmp_path / "out"
    output.mkdir()
    for name in ("1.in", "1.out", "99.in", "99.out"):
        (output / name).write_text("old", encoding="utf-8")
    archive = tmp_path / "data.zip"
    cmd_gen(str(problem), str(output), str(archive), 3, False)
    _assert_cases(archive)
    assert (output / "1.in").read_text().strip() == "1"
    assert (output / "99.in").read_text() == "old"


def test_cli_agent_cpp_tools_self_check_and_batch(problem, tmp_path, monkeypatch):
    from agent import llm
    from config import settings

    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("C++ compiler unavailable")
    for name, source in {
        "gen": '#include <cstdlib>\n#include <iostream>\nint main(int, char** argv){std::cout << 1 + std::atoi(argv[6]);}',
        "validator": '#include <iostream>\nint main(){int n; return !(std::cin >> n && n >= 1 && n <= 15);}',
    }.items():
        path = problem / f"{name}.cpp"
        path.write_text(source, encoding="utf-8")
        subprocess.run([compiler, str(path), "-o", str(problem / gen_data._exe(name))], check=True, timeout=60)

    monkeypatch.setattr(settings, "validate_runtime", lambda **kwargs: None)
    turns = []

    def chat(messages, schemas):
        names = {schema["function"]["name"] for schema in schemas}
        if not turns:
            assert names == {"read_file", "read_range", "search_authoring_guides", "write_gen", "write_validate",
                             "run_self_check", "finish"}
            assert "gen.cpp" in messages[1]["content"] and "validator.cpp" in messages[1]["content"]
            turns.append("run_self_check")
            return [llm.Action("run_self_check", {}, "check")]
        assert "write_gen" not in names
        assert any(msg.get("tool_call_id") == "check" and msg["content"].startswith("OK") for msg in messages)
        turns.append("finish")
        return [llm.Action("finish", {"summary": "自检通过"}, "finish")]

    monkeypatch.setattr(llm, "chat", chat)
    archive = tmp_path / "data.zip"
    cmd_gen(str(problem), str(tmp_path / "out"), str(archive), 3, False)
    assert turns == ["run_self_check", "finish"]
    _assert_cases(archive)


def test_real_python_failure_never_retries_without_index_or_publishes(problem, tmp_path, monkeypatch):
    for name in ("gen.py", "validate.py"):
        (problem / name).write_text("", encoding="utf-8")
    calls = []

    def fail(command, **kwargs):
        calls.append(command)
        return 2, "", "usage: gen.py\ngen.py: error: invalid fixture data"

    monkeypatch.setattr(gen_data, "safe_run", fail)
    output = tmp_path / "out"
    output.mkdir()
    (output / "1.in").write_text("previous", encoding="utf-8")
    archive = tmp_path / "data.zip"
    archive.write_bytes(b"previous archive")
    with pytest.raises(RuntimeError, match="invalid fixture data"):
        cmd_gen(str(problem), str(output), str(archive), 3, False)
    assert calls and all("--index" in command and "--count" in command for command in calls)
    assert archive.read_bytes() == b"previous archive"
    assert (output / "1.in").read_text() == "previous"


def test_batch_learns_legacy_args_by_type_and_rechecks_a_changed_parser(problem, tmp_path, monkeypatch):
    (problem / "gen.py").touch()
    (problem / "validate.py").touch()
    monkeypatch.setattr(gen_data.os, "cpu_count", lambda: 1)
    indexed_calls = []
    basic_calls = []
    modern = False

    def run(command, **kwargs):
        if "--seed" not in command:
            return 0, kwargs.get("stdin", ""), ""
        seed = int(command[command.index("--seed") + 1])
        kind = command[command.index("--type") + 1]
        indexed = "--index" in command
        (indexed_calls if indexed else basic_calls).append((kind, seed))
        uses_legacy = not modern and (kind == "edge_n1" or (kind == "random" and seed < 5))
        if uses_legacy and indexed:
            return 2, "", f"usage: gen.py\ngen.py: error: unrecognized arguments: --index {seed} --count 15"
        if not uses_legacy and not indexed:
            return 2, "", "usage: gen.py\ngen.py: error: the following arguments are required: --index, --count"
        return 0, str(seed), ""

    monkeypatch.setattr(gen_data, "safe_run", run)
    spec = {"count": 15, "constraints": {"n": [1, 15]}, "edge_cases": ["edge_n1", "edge_nmax"],
            "std_cmd": "reference"}
    first = gen_data.generate(spec, str(problem), str(tmp_path / "first"), verbose=False)
    assert first["ok"] == 15 and not first["failures"]
    assert indexed_calls == [("edge_n1", 0), ("edge_nmax", 1), ("random", 2),
                             *(("random", seed) for seed in range(5, 15))]
    assert basic_calls == [("edge_n1", 0), *(("random", seed) for seed in range(2, 6))]
    assert (tmp_path / "first" / "6.in").read_text() == "5\n"

    # Leave a confirmed legacy interface at the end of one batch.
    def legacy(command, **kwargs):
        if "--index" in command:
            i = command[command.index("--index") + 1]
            return 2, "", f"usage: gen.py\ngen.py: error: unrecognized arguments: --index {i} --count 15"
        return 0, "1", ""

    monkeypatch.setattr(gen_data, "safe_run", legacy)
    assert gen_data.generate(spec, str(problem), str(tmp_path / "legacy"), verbose=False)["ok"] == 15
    indexed_calls.clear()
    basic_calls.clear()
    modern = True
    monkeypatch.setattr(gen_data, "safe_run", run)
    assert gen_data.generate(spec, str(problem), str(tmp_path / "modern"), verbose=False)["ok"] == 15
    assert len(indexed_calls) == 15 and not basic_calls


def test_agent_failure_stops_before_batch(problem, tmp_path, monkeypatch):
    from agent import core
    from config import settings

    monkeypatch.setattr(settings, "validate_runtime", lambda **kwargs: None)
    monkeypatch.setattr(core, "run", lambda *args, **kwargs: "失败：自检未通过")
    monkeypatch.setattr(gen_data, "generate", lambda *args, **kwargs: pytest.fail("unexpected batch"))
    with pytest.raises(RuntimeError, match="自检未通过"):
        cmd_gen(str(problem), str(tmp_path / "out"), str(tmp_path / "data.zip"), 3, False)
    assert not (tmp_path / "data.zip").exists()
