"""任务返回值和续跑预检查：只使用临时目录与同步假 worker。"""
import importlib

import pytest

from runners import job as job_runner, resume
from storage import job_store

api = importlib.import_module("server.app")


@pytest.fixture
def isolated_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(job_store, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(resume, "JOBS_DIR", tmp_path)
    return tmp_path


@pytest.mark.parametrize("result", [
    {"count": 18, "special_failed": True},
    {"kind": "done", "short_circuit": True},
])
def test_run_job_propagates_result(monkeypatch, result):
    monkeypatch.setattr(job_runner, "_run_job_impl", lambda *args, **kwargs: result)
    job = job_store.Job(id="unit-job")
    assert job_runner.run_job(job, "print(1)", "python", "stmt", "range") is result


def test_short_circuit_returns_resume_info(isolated_jobs, monkeypatch):
    job_dir = isolated_jobs / "child"
    job_dir.mkdir()
    info = {"short_circuit": True, "parent_job_id": "parent"}
    monkeypatch.setattr(job_runner.scaffold, "setup_job_dir", lambda *args: job_dir)
    monkeypatch.setattr(job_runner.scaffold, "save_problem_workspace", lambda *args, **kwargs: None)
    monkeypatch.setattr(resume, "try_resume", lambda *args, **kwargs: (info, ""))
    job = job_store.Job(id="child")
    assert job_runner.run_job(job, "print(1)", "python", "stmt", "range") is info


@pytest.mark.parametrize("special_failed", [True, False])
def test_worker_records_top_level_special_failure(isolated_jobs, monkeypatch, special_failed):
    job = job_store.Job(id="submitted")
    directory = isolated_jobs / job.id
    directory.mkdir()
    (directory / "data.zip").write_bytes(b"zip")
    monkeypatch.setattr(job_store, "create_job", lambda: job)
    monkeypatch.setattr(job_store, "acquire_job_slot", lambda *args: True)
    monkeypatch.setattr(job_store, "release_job_slot", lambda: None)
    monkeypatch.setattr(job_store, "mark_job_started", lambda j: setattr(j, "status", job_store.JobStatus.RUNNING))
    monkeypatch.setattr(job_store, "mark_job_finished", lambda *args: None)
    monkeypatch.setattr(api, "run_job", lambda *args, **kwargs: {
        "count": 18, "special_failed": special_failed,
    })

    class ImmediateThread:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(api.threading, "Thread", ImmediateThread)
    req = api.JobRequest(std_code="print(1)")
    fingerprint = resume.generation_fingerprint(req.model_dump())
    resume.save_request_fingerprint(directory, fingerprint)
    response = api.submit(req)
    assert response["job_id"] == job.id
    assert job.status == job_store.JobStatus.DONE
    context = resume._load_success_context(directory)
    assert context is not None
    assert context["special_failed"] is special_failed
    assert context["kind"] == ("partial" if special_failed else "done")
    done = resume.describe_done_job(job.id, request_fingerprint=fingerprint)
    assert (done is None) is special_failed


@pytest.mark.parametrize("partial", [True, False])
def test_check_resume_explicit_partial_or_failed_uses_canonical_module(
    isolated_jobs, partial,
):
    directory = isolated_jobs / "parent"
    directory.mkdir()
    req = api.ResumeCheckRequest(std_code="print(1)", prefer_parent_id="parent")
    resume.save_request_fingerprint(directory, resume.generation_fingerprint(req.model_dump()))
    if partial:
        (directory / "data.zip").write_bytes(b"zip")
        resume.write_success_context(directory, "parent", "", req.std_code, "python", special_failed=True)
    result = api.check_resume(req)
    assert result["can_resume"] is True
    assert result["kind"] == ("partial" if partial else "failed")
    assert result["parent_job_id"] == "parent"
