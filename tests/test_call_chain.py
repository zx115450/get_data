import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from agent import call_chain
from agent.trace import log_event, trace_context


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_parallel_jobs_keep_their_sinks_and_link_events_to_their_own_spans(tmp_path):
    concurrent = Barrier(2)

    def child():
        with call_chain.span("test.worker"):
            concurrent.wait(timeout=5)
            log_event(step=1, tool="finish", result="OK")

    def run(job):
        with trace_context(job_id=job, path=tmp_path / job / "agent_trace.jsonl"):
            with call_chain.span("job.run"):
                with ThreadPoolExecutor(1) as workers:
                    workers.submit(call_chain.capture(child)).result(timeout=10)

    with ThreadPoolExecutor(2) as jobs:
        list(jobs.map(run, ["one", "two"]))

    ids = set()
    for job in ("one", "two"):
        worker, root = rows(tmp_path / job / "call_chain.jsonl")
        event, = rows(tmp_path / job / "agent_trace.jsonl")
        assert root["parent_span_id"] is None
        assert worker["parent_span_id"] == root["span_id"]
        assert worker["trace_id"] == event["trace_id"] == root["trace_id"]
        assert worker["span_id"] == event["span_id"]
        assert event["job"] == job
        ids.add(root["trace_id"])
    assert len(ids) == 2


def test_nested_sink_starts_new_trace_and_restores_parent_after_exception(tmp_path):
    outer = tmp_path / "outer" / "agent_trace.jsonl"
    inner = tmp_path / "inner" / "agent_trace.jsonl"
    with trace_context(path=outer), call_chain.span("cli.gen"):
        before = call_chain.current_ids()
        with pytest.raises(RuntimeError, match="private fixture"):
            with trace_context(path=inner), call_chain.span("job.run"):
                raise RuntimeError("private fixture")
        assert call_chain.current_ids() == before
    assert not call_chain.current_ids()
    failed, = rows(inner.with_name("call_chain.jsonl"))
    assert failed["status"] == "ERROR" and failed["parent_span_id"] is None
    assert failed["trace_id"] != before["trace_id"]
    assert "private fixture" not in str(failed)
    success, = rows(outer.with_name("call_chain.jsonl"))
    assert success["status"] == "OK"


def test_unwritable_span_file_preserves_result_and_exception(tmp_path):
    (tmp_path / "call_chain.jsonl").mkdir()
    with trace_context(path=tmp_path / "agent_trace.jsonl"):
        with call_chain.span("test.worker"):
            assert call_chain.current_ids()["span_id"]
        with pytest.raises(ValueError, match="original failure"):
            with call_chain.span("test.worker"):
                raise ValueError("original failure")
