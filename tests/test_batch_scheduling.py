import json
from pathlib import Path
from threading import Event

import pytest

from pipeline import gen_data


@pytest.fixture
def batch(tmp_path, monkeypatch):
    (tmp_path / "gen.py").touch()
    (tmp_path / "validate.py").touch()
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(gen_data.os, "cpu_count", lambda: 2)
    spec = {"count": 15, "constraints": {"n": [0, 20]}, "edge_cases": [], "std_cmd": "standard"}

    def run(generator, **options):
        def safe_run(command, stdin=None, **limits):
            if "--seed" in command:
                return generator(int(command[command.index("--index") + 1]),
                                 int(command[command.index("--seed") + 1]),
                                 command[command.index("--type") + 1])
            if command == "standard":
                return 0, f"answer {stdin.strip()}\n", ""
            assert Path(command[-1]).name == "validate.py"
            return 0, "", ""
        monkeypatch.setattr(gen_data, "safe_run", safe_run)
        return gen_data.generate(spec, str(tmp_path), str(out), verbose=False, **options)

    return run, spec, out


def test_slow_first_case_does_not_block_publish_or_allow_unbounded_submission(batch, monkeypatch):
    run, spec, out = batch
    first_can_finish = Event()
    submitted = []

    class RecordingPool(gen_data.concurrent.futures.ThreadPoolExecutor):
        def submit(self, fn, index, *args):
            assert len(submitted) - len(list(out.glob("*.out"))) < 2
            submitted.append(index)
            if index == 2:
                assert (out / "2.out").read_text() == "answer 1\n"
                assert not (out / "1.in").exists()
                first_can_finish.set()
            return super().submit(fn, index, *args)

    monkeypatch.setattr(gen_data.concurrent.futures, "ThreadPoolExecutor", RecordingPool)

    def generate(index, seed, kind):
        if index == 0:
            assert first_can_finish.wait(5)
        assert seed == index and kind == "random"
        return 0, str(index), ""

    stats = run(generate)
    assert submitted == list(range(spec["count"]))
    assert (stats["ok"], stats["reused"], stats["bad"], stats["failures"]) == (15, 0, 0, [])
    assert stats["valid_rate"] == 1
    assert stats["in_bytes"] == sum(p.stat().st_size for p in out.glob("*.in"))
    assert stats["out_bytes"] == sum(p.stat().st_size for p in out.glob("*.out"))
    assert stats["total_bytes"] == stats["in_bytes"] + stats["out_bytes"]
    for i in range(15):
        assert (out / f"{i+1}.in").read_text() == f"{i}\n"
        assert (out / f"{i+1}.out").read_text() == f"answer {i}\n"


def test_out_of_order_failures_keep_index_order_and_seed_retries(batch):
    run, _, out = batch
    later_finished = Event()
    failed_seeds = {0: [], 1: []}

    def generate(index, seed, kind):
        if index == 0:
            assert later_finished.wait(5)
        if index == 2:
            later_finished.set()
        if index in failed_seeds:
            failed_seeds[index].append(seed)
            return 1, "", f"bad {index}"
        return 0, str(index), ""

    stats = run(generate)
    assert stats["ok"] == 13 and stats["bad"] == 2
    assert [item["index"] for item in stats["failures"]] == [1, 2]
    for index, item in enumerate(stats["failures"]):
        assert item["planned_type"] == "random" and f"bad {index}" in item["error"]
        assert item["input_preview"] == ""
        assert failed_seeds[index] == [index + 15 * attempt for attempt in range(4)]
        assert not (out / f"{index+1}.in").exists() and not (out / f"{index+1}.out").exists()


def test_fault_during_overwrite_leaves_no_mixed_pair_and_resume_repairs_it(batch, monkeypatch):
    run, _, out = batch
    monkeypatch.setattr(gen_data.os, "cpu_count", lambda: 1)
    for number in range(1, 16):
        (out / f"{number}.in").write_text("old input")
        (out / f"{number}.out").write_text("old answer")
    replace = Path.replace

    def fail_answer(path, target):
        if target == out / "1.out":
            raise OSError("injected write failure")
        return replace(path, target)

    def generate(index, seed, kind):
        return 0, str(index), ""

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_answer)
        with pytest.raises(OSError, match="injected write failure"):
            run(generate, reuse_existing=False)
    assert (out / "1.in").read_text() == "0\n"
    assert not (out / "1.out").exists()
    assert not any(path.is_dir() for path in out.iterdir())
    stats = run(generate)
    assert stats["ok"] == 15 and stats["reused"] == 14
    assert (out / "1.out").read_text() == "answer 0\n"
    assert (out / "2.out").read_text() == "old answer"


def test_regular_and_special_phases_reuse_only_complete_pairs(batch):
    run, spec, out = batch
    spec.update(count=17, special_samples_count=2, special_samples_desc="special property")
    calls = []
    (out / "1.in").write_text("cached")
    (out / "1.out").write_text("cached answer")
    (out / "2.out").write_text("orphan")

    def generate(index, seed, kind):
        calls.append((index, kind))
        return 0, str(index), ""

    regular = run(generate, skip_special=True)
    assert regular["ok"] == 15 and regular["reused"] == 1 and regular["bad"] == 0
    assert sorted(calls) == [(i, "random") for i in range(1, 15)]
    assert (out / "2.in").read_text() == "1\n" and (out / "2.out").read_text() == "answer 1\n"
    calls.clear()
    special = run(generate, only_special=True)
    assert special["ok"] == 17 and special["reused"] == 15 and special["bad"] == 0
    assert sorted(calls) == [(15, "special_samples"), (16, "special_samples")]


def test_worker_exception_preserves_previously_completed_pairs(batch, monkeypatch):
    run, _, out = batch
    monkeypatch.setattr(gen_data.os, "cpu_count", lambda: 1)

    def fail_second(index, seed, kind):
        if index == 1:
            raise RuntimeError("generator crashed")
        return 0, str(index), ""

    with pytest.raises(RuntimeError, match="generator crashed"):
        run(fail_second)
    assert {p.name for p in out.iterdir()} == {"1.in", "1.out"}
    assert (out / "1.out").read_text() == "answer 0\n"
    stats = run(lambda index, seed, kind: (0, str(index), ""))
    assert stats["ok"] == 15 and stats["reused"] == 1


def test_batch_trace_links_failed_slot_and_does_not_reexecute_reused_pair(batch, tmp_path):
    from agent.trace import trace_context

    run, _, out = batch
    (out / "1.in").write_text("cached")
    (out / "1.out").write_text("cached answer")

    def generate(index, seed, kind):
        if index == 4:
            return 1, "", "private error from generator"
        return 0, str(index), ""

    with trace_context(path=tmp_path / "agent_trace.jsonl"):
        stats = run(generate)
    assert stats["bad"] == 1
    raw = (tmp_path / "call_chain.jsonl").read_text(encoding="utf-8")
    assert "private error" not in raw
    *cases, parent = map(json.loads, raw.splitlines())
    assert parent["status"] == "ERROR"
    assert parent["attributes"] == {"count": 15, "ok": 14, "bad": 1, "reused": 1}
    assert all(case["parent_span_id"] == parent["span_id"] for case in cases)
    assert sorted(case["attributes"]["index"] for case in cases) == list(range(2, 16))
    assert [case["attributes"]["index"] for case in cases if case["status"] == "ERROR"] == [5]
