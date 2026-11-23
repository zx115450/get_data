"""同一 Agent 调用内的快速自检凭证；不跨任务持久化，不复用 full 验收。"""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class VerificationRecord:
    fingerprint: str
    result: str


@dataclass
class VerificationCapture:
    record: VerificationRecord | None = None


_capture: ContextVar[VerificationCapture | None] = ContextVar("verification_capture", default=None)


@contextmanager
def capture_verification():
    capture = VerificationCapture()
    token = _capture.set(capture)
    try:
        yield capture
    finally:
        _capture.reset(token)


def regular_fast_fingerprint() -> str | None:
    """保守绑定源码、二进制、range、标程命令与依赖；读不到则禁止复用。"""
    from agent.tools.context import _wd, _std, _exe, _SANDBOX

    work = _wd().resolve()
    names = {
        "range.json", "gen.cpp", "gen.py", "validator.cpp", "validate.py",
        "std.cpp", "std.py", _exe("gen"), _exe("validator"), _exe("std"),
    }
    try:
        # 状态/进度 JSON 在工具回调中持续变化，不属于被测输入；range 单独绑定。
        # Python/本地头文件（含子目录）以及公共库头文件均纳入依赖。
        paths = {p for p in work.rglob("*") if p.is_file() and p.suffix in {".py", ".h", ".hpp"}}
        paths.update(work / name for name in names)
        paths.update(p for p in _SANDBOX.rglob("*") if p.is_file() and p.suffix in {".h", ".hpp"})
        command = _std()
        # 复杂外部命令的环境/依赖无法可靠判定，放弃复用。
        if command and not Path(command).is_file():
            return None
        if command:
            paths.add(Path(command).resolve())
        digest = hashlib.sha256(f"regular-fast-v1:{work}:{command}".encode("utf-8"))
        for path in sorted(paths, key=str):
            digest.update(str(path).encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes() if path.is_file() else b"<missing>")
            digest.update(b"\0")
        return digest.hexdigest()
    except (OSError, ValueError):
        return None


def verification_started(*, fast_mode=False, tiny_mode=False, skip_special=False, special_only=False):
    if _capture.get() is None or not fast_mode or tiny_mode or not skip_special or special_only:
        return None
    return regular_fast_fingerprint()


def verification_finished(before: str | None, result: str) -> None:
    capture = _capture.get()
    if capture is None:
        return
    # 后续任何检查/失败都使此前凭证失效；只留本次成功且输入稳定的 fast 结果。
    capture.record = None
    if before and isinstance(result, str) and result.startswith("OK"):
        if regular_fast_fingerprint() == before:
            capture.record = VerificationRecord(before, result)


def matching_fast_result(record: VerificationRecord | None) -> str | None:
    if record is not None and regular_fast_fingerprint() == record.fingerprint:
        return record.result
    return None
