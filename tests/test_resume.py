"""runners/resume：SHA256 指纹与同题复用判定。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from runners import resume

from runners.resume import (
    RESUME_LEVEL_EMPTY,
    RESUME_LEVEL_FULL,
    RESUME_LEVEL_GEN_VAL,
    RESUME_LEVEL_RANGE,
    RESUME_VERSION,
    classify_resume_dir,
    find_matching_parent_job,
    load_parent_failure_context,
    text_hash,
)


class TestTextHash:
    def test_stable_sha256(self):
        assert text_hash("abc") == hashlib.sha256(b"abc").hexdigest()

    def test_differs(self):
        assert text_hash("a") != text_hash("b")


class TestClassifyResumeDir:
    def test_empty(self, tmp_path: Path):
        info = classify_resume_dir(tmp_path)
        assert info["resume_level"] == RESUME_LEVEL_EMPTY
        assert info["has_range"] is False

    def test_range_only(self, tmp_path: Path):
        (tmp_path / "range.json").write_text("{}", encoding="utf-8")
        info = classify_resume_dir(tmp_path)
        assert info["resume_level"] == RESUME_LEVEL_RANGE
        assert info["has_range"] is True

    def test_gen_val(self, tmp_path: Path, monkeypatch):
        (tmp_path / "range.json").write_text("{}", encoding="utf-8")
        (tmp_path / "gen.cpp").write_text("x", encoding="utf-8")
        (tmp_path / "validator.cpp").write_text("y", encoding="utf-8")
        # has_gen_val_at_resume 可能还检查 exe；打补丁保证测到 gen_val 级别
        monkeypatch.setattr(
            "runners.resume.has_gen_val_at_resume",
            lambda d: True,
        )
        info = classify_resume_dir(tmp_path)
        assert info["resume_level"] == RESUME_LEVEL_GEN_VAL
        assert info["has_gen_val"] is True

    def test_full_with_out_good(self, tmp_path: Path, monkeypatch):
        (tmp_path / "range.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(
            "runners.resume.has_gen_val_at_resume",
            lambda d: True,
        )
        og = tmp_path / "out.good"
        og.mkdir()
        (og / "1.in").write_text("1\n", encoding="utf-8")
        info = classify_resume_dir(tmp_path)
        assert info["resume_level"] == RESUME_LEVEL_FULL


class TestFailureContext:
    def test_load_valid(self, tmp_path: Path):
        ctx = {
            "v": 1,
            "resume_version": RESUME_VERSION,
            "statement_hash": "s",
            "std_hash": "t",
            "lang": "cpp",
        }
        (tmp_path / "failure_context.json").write_text(
            json.dumps(ctx), encoding="utf-8"
        )
        loaded = load_parent_failure_context(tmp_path)
        assert loaded is not None
        assert loaded["statement_hash"] == "s"

    def test_reject_bad_version(self, tmp_path: Path):
        (tmp_path / "failure_context.json").write_text(
            json.dumps({"v": 99}), encoding="utf-8"
        )
        assert load_parent_failure_context(tmp_path) is None

    def test_find_matching_parent(self, tmp_path: Path, monkeypatch):
        jobs = tmp_path / "jobs"
        parent = jobs / "20260806_120000"
        parent.mkdir(parents=True)
        ctx = {
            "v": 1,
            "resume_version": RESUME_VERSION,
            "statement_hash": "stmt",
            "std_hash": "std",
            "lang": "cpp",
        }
        (parent / "failure_context.json").write_text(
            json.dumps(ctx), encoding="utf-8"
        )
        monkeypatch.setattr("runners.resume.JOBS_DIR", jobs)
        hit = find_matching_parent_job("stmt", "std", "cpp", lookback=5)
        assert hit is not None
        d, loaded = hit
        assert d == parent
        assert loaded["lang"] == "cpp"

    def test_find_no_match(self, tmp_path: Path, monkeypatch):
        jobs = tmp_path / "jobs"
        jobs.mkdir()
        monkeypatch.setattr("runners.resume.JOBS_DIR", jobs)
        assert find_matching_parent_job("x", "y", "cpp") is None


class TestGenerationFingerprint:
    @pytest.mark.parametrize("field,value", [
        ("std_code", "new source"), ("lang", "cpp"),
        ("problem_statement", "new statement"), ("data_range_desc", "n<=20"),
        ("output_desc", "yes/no"), ("problem_type", ["tree"]),
        ("range_json", {"count": 30}), ("special_judge", True),
        ("builtin_checker", "wcmp"), ("gen_user_hint", "more boundaries"),
        ("special_samples_desc", "hard cases"), ("special_samples_count", 2),
        ("auto_discover_special", True),
    ])
    def test_changed_generation_input_refuses_explicit_and_automatic_reuse(
        self, tmp_path, monkeypatch, field, value,
    ):
        parent = tmp_path / "parent"
        child = tmp_path / "child"
        parent.mkdir()
        child.mkdir()
        (parent / "data.zip").write_bytes(b"old zip")
        resume.write_success_context(parent, "parent", "", "", "python")
        resume.save_request_fingerprint(parent, resume.generation_fingerprint({}))
        monkeypatch.setattr(resume, "JOBS_DIR", tmp_path)
        monkeypatch.setattr(resume.job_store, "add_progress", lambda *args: None)
        fingerprint = resume.generation_fingerprint({field: value})
        info, _ = resume.try_resume_from_parent(
            SimpleNamespace(), child, "parent", request_fingerprint=fingerprint,
        )
        assert info is None
        assert not (child / "data.zip").exists()
        assert resume.find_matching_done_jobs(
            text_hash(""), text_hash(""), "python", request_fingerprint=fingerprint,
        ) == []

    def test_resume_intent_does_not_change_fingerprint(self):
        assert resume.generation_fingerprint({}) == resume.generation_fingerprint({
            "resume_context": {"parent_job_id": "other"}, "skip_resume": True,
            "lookback": 30, "prefer_parent_id": "other",
        })

    def test_missing_fingerprint_is_not_automatically_reusable(self, tmp_path):
        assert not resume.request_matches(tmp_path, resume.generation_fingerprint({}))


class TestResumeArtifacts:
    def test_partial_cleanup_runs_after_copy_and_snapshot_restore(self, tmp_path, monkeypatch):
        parent, child = tmp_path / "parent", tmp_path / "child"
        parent.mkdir()
        child.mkdir()
        for name in ("gen.cpp.good", "validator.cpp.good", "gen_special.cpp"):
            (parent / name).write_text("source", encoding="utf-8")
        out = parent / "out.good"
        out.mkdir()
        (out / "1.in").write_text("stale input", encoding="utf-8")
        (out / "1.out").write_text("stale output", encoding="utf-8")
        (parent / "data.zip").write_bytes(b"partial zip")
        resume.write_success_context(parent, "parent", "stmt", "std", "cpp", special_failed=True)
        monkeypatch.setattr(resume, "JOBS_DIR", tmp_path)
        monkeypatch.setattr(resume.job_store, "add_progress", lambda *args: None)
        info, _ = resume.try_resume_from_parent(SimpleNamespace(), child, "parent")
        assert info["kind"] == "partial"
        assert info["short_circuit"] is False
        assert info["has_out_good"] is False
        assert not (child / "data.zip").exists()
        assert not (child / "gen_special.cpp").exists()
        assert (child / "gen.cpp").is_file()
        for name in ("out", "out.good"):
            assert not list((child / name).glob("*.in"))
            assert not list((child / name).glob("*.out"))
        assert (out / "1.in").read_text(encoding="utf-8") == "stale input"
        assert (parent / "gen_special.cpp").is_file()

    def test_plan_fingerprint_copied_with_plan(self, tmp_path):
        parent, child = tmp_path / "parent", tmp_path / "child"
        parent.mkdir()
        child.mkdir()
        for name in ("gen_plan.md", "gen_plan.range_fp"):
            (parent / name).write_text(name, encoding="utf-8")
        copied = resume.copy_resume_artifacts(parent, child)
        for name in ("gen_plan.md", "gen_plan.range_fp"):
            assert name in copied
            assert (child / name).read_text(encoding="utf-8") == name
