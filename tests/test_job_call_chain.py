import json
from queue import Queue
from threading import Barrier, BoundedSemaphore
from types import SimpleNamespace

import pytest

from agent import call_chain, trace
from agent.budget import CodingBudget
from runners import job as runner, resume
from runners.repair import execute_repairs
from server import app as desktop
from storage import job_store


def test_desktop_workers_keep_their_own_job_and_failure_trace(tmp_path, monkeypatch):
    monkeypatch.setattr(job_store, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(job_store, "_store", {})
    monkeypatch.setattr(job_store, "_job_slots", BoundedSemaphore(2))
    rendezvous = Barrier(2, timeout=15)
    completed = Queue()
    finish = job_store.mark_job_finished

    def observe_finish(job):
        finish(job)
        completed.put((job.id, trace.get_trace_path(), call_chain.current_ids()))

    monkeypatch.setattr(job_store, "mark_job_finished", observe_finish)

    def try_resume(job, job_dir, statement, *args, **kwargs):
        rendezvous.wait()
        if statement == "private-failure-statement":
            raise RuntimeError("private-failure-detail")
        return {"short_circuit": True, "parent_job_id": "fixture"}, ""

    monkeypatch.setattr(resume, "try_resume", try_resume)
    statuses = {}
    for label, status in (("private-success-statement", "OK"), ("private-failure-statement", "ERROR")):
        request = desktop.JobRequest(std_code="private-source", problem_statement=label)
        statuses[desktop.submit(request)["job_id"]] = status
    trace_ids = set()
    for _ in statuses:
        job_id, sink, current = completed.get(timeout=20)
        assert sink is None and current == {}
        raw = (tmp_path / job_id / "call_chain.jsonl").read_text(encoding="utf-8")
        assert "private-" not in raw
        spans = {row["name"]: row for row in map(json.loads, raw.splitlines())}
        parent, child = spans["job.run"], spans["job.resume"]
        assert parent["status"] == child["status"] == statuses[job_id]
        assert child["trace_id"] == parent["trace_id"]
        assert child["parent_span_id"] == parent["span_id"] and parent["parent_span_id"] is None
        if statuses[job_id] == "OK":
            assert parent["attributes"]["reused_package"] is True
        trace_ids.add(parent["trace_id"])
    assert len(trace_ids) == 2


def test_job_verification_failure_then_repair_records_retry_without_text(tmp_path):
    checks = iter(["FAIL: private validation diagnostics", "OK"])
    with trace.trace_context(path=tmp_path / "agent_trace.jsonl"):
        with call_chain.span("job.generate_programs"):
            result = execute_repairs(
                initial_verification=None, fast_check=lambda record: next(checks), full_check=lambda: "OK",
                repair=lambda *args: None, on_check=lambda text: None,
                on_progress=lambda text: None, budget=CodingBudget(),
            )
    assert result.status == "passed"
    raw = (tmp_path / "call_chain.jsonl").read_text(encoding="utf-8")
    assert "private" not in raw
    *children, parent = map(json.loads, raw.splitlines())
    assert [row["name"] for row in children] == ["job.verify", "job.repair", "job.verify", "job.verify"]
    assert [row["status"] for row in children] == ["ERROR", "OK", "OK", "OK"]
    assert children[-1]["attributes"]["tier"] == "full"
    assert children[1]["attributes"] == {"action": "fix", "attempt": 1}
    assert all(row["parent_span_id"] == parent["span_id"] for row in children)


def test_artifact_failure_identifies_the_stage_after_agent_finishes(tmp_path, monkeypatch):
    monkeypatch.setattr(job_store, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(runner.tools, "set_context", lambda *args: None)
    monkeypatch.setattr(runner.agent, "prepare_generation_context",
                        lambda *args, **kwargs: SimpleNamespace(statement="", output_description="", std_for_prompt=""))
    monkeypatch.setattr(runner.agent, "run_gen_agent", lambda *args, **kwargs: ("done", []))
    job = job_store.Job(id="missing-range")
    job_store.mark_job_started(job)
    try:
        with pytest.raises(RuntimeError, match="range.json"):
            runner.run_job(job, "print(42)", "python", "输出 42", "", skip_resume=True)
    finally:
        job_store.mark_job_finished(job)
    raw = (tmp_path / job.id / "call_chain.jsonl").read_text(encoding="utf-8")
    spans = {row["name"]: row for row in map(json.loads, raw.splitlines())}
    assert spans["job.generate_programs"]["status"] == "OK"
    assert spans["job.validate_artifacts"]["status"] == "ERROR"
    assert spans["job.validate_artifacts"]["parent_span_id"] == spans["job.run"]["span_id"]
    assert "job.batch_and_pack" not in spans
