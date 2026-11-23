"""同一编码调用内自检凭证：成功可复用，输入变化/失败/模式变化必须重验。"""
import importlib

import pytest

from agent import verification
from agent.tools import context
from runners import agent as runner

self_check = importlib.import_module("agent.tools.self_check")


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "_wd", lambda: tmp_path)
    monkeypatch.setattr(context, "_std", lambda: "")
    monkeypatch.setattr(context, "_SANDBOX", tmp_path / "sandbox")
    (tmp_path / "range.json").write_text('{"count":15}', encoding="utf-8")
    (tmp_path / "gen.cpp").write_text("gen v1", encoding="utf-8")
    return tmp_path


def test_successful_fast_reused_without_second_execution(work, monkeypatch):
    calls = []
    monkeypatch.setattr(self_check, "_run_self_check_impl", lambda **kwargs: calls.append(kwargs) or "OK: fast")
    def code(*args, **kwargs):
        result = self_check.run_self_check(fast_mode=True, skip_special=True)
        # 实际工具回调会改进度文件，不能使正常凭证失效。
        (work / "job_status.json").write_text('{"progress":"updated"}', encoding="utf-8")
        return result

    monkeypatch.setattr(runner, "agent_run", code)
    summary, record = runner._run_coding_stage("task")
    assert summary == "OK: fast"
    assert record is not None
    assert runner._verify_coding_stage(record) == "OK: fast"
    assert len(calls) == 1
    # full 是不同的检查，不因 fast 凭证跳过。
    self_check.run_self_check(skip_special=True)
    assert len(calls) == 2


@pytest.mark.parametrize("name", ["gen.cpp", "validator.cpp", "range.json", "std.cpp", "helper.py", "local.hpp"])
def test_changed_input_invalidates_record(work, monkeypatch, name):
    monkeypatch.setattr(self_check, "_run_self_check_impl", lambda **kwargs: "OK")
    with verification.capture_verification() as capture:
        self_check.run_self_check(fast_mode=True, skip_special=True)
    assert capture.record is not None
    (work / name).write_text("changed", encoding="utf-8")
    assert verification.matching_fast_result(capture.record) is None


def test_changed_dependencies_during_check_not_recorded(work, monkeypatch):
    def check(**kwargs):
        (work / "gen.cpp").write_text("changed during check", encoding="utf-8")
        return "OK"

    monkeypatch.setattr(self_check, "_run_self_check_impl", check)
    with verification.capture_verification() as capture:
        self_check.run_self_check(fast_mode=True, skip_special=True)
    assert capture.record is None


def test_failed_check_clears_previous_success(work, monkeypatch):
    results = iter(["OK", "ERROR: failure"])
    monkeypatch.setattr(self_check, "_run_self_check_impl", lambda **kwargs: next(results))
    with verification.capture_verification() as capture:
        self_check.run_self_check(fast_mode=True, skip_special=True)
        assert capture.record is not None
        self_check.run_self_check(fast_mode=True, skip_special=True)
        assert capture.record is None


@pytest.mark.parametrize("args", [
    {"skip_special": True},
    {"fast_mode": True, "tiny_mode": True, "skip_special": True},
    {"fast_mode": True, "special_only": True},
    {"fast_mode": True},
])
def test_other_modes_not_reused_as_regular_fast(work, monkeypatch, args):
    monkeypatch.setattr(self_check, "_run_self_check_impl", lambda **kwargs: "OK")
    with verification.capture_verification() as capture:
        self_check.run_self_check(**args)
    assert capture.record is None


def test_no_capture_never_creates_global_record(work, monkeypatch):
    monkeypatch.setattr(self_check, "_run_self_check_impl", lambda **kwargs: "OK")
    self_check.run_self_check(fast_mode=True, skip_special=True)
    with verification.capture_verification() as capture:
        assert capture.record is None


def test_unresolved_external_command_disables_reuse(work, monkeypatch):
    monkeypatch.setattr(context, "_std", lambda: "python external.py")
    assert verification.regular_fast_fingerprint() is None
