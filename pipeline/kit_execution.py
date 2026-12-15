"""Execute a confirmed Web plan on the local machine with trusted programs."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from agent import call_chain
from pipeline.contest_flow import case_steps
from pipeline.gen_data import DEFAULT_MEMORY_LIMIT_MB, DEFAULT_TIME_LIMIT_MS
from sandbox import run as limits
from server.web.workflow.contracts import AllocationPlan
from server.web.workflow.range_contract import MachineRange
from utils.runtime_paths import bundle_root


def _snapshot(source: Path, role: str, stage: Path) -> tuple[Path, str]:
    if source.suffix.lower() not in {".py", ".cpp"} or not source.is_file():
        raise ValueError(f"{role}需要本地的 .py 或 .cpp 文件")
    content = source.read_bytes()
    target = stage / (role + source.suffix.lower())
    target.write_bytes(content)
    return target, hashlib.sha256(content).hexdigest()


def _program(source: Path, role: str, stage: Path) -> list[str]:
    if source.suffix.lower() == ".py":
        return [sys.executable, str(source)]
    compiler = shutil.which("g++")
    if not compiler:
        raise RuntimeError(f"编译{role}需要 g++")
    binary = stage / (role + (".exe" if os.name == "nt" else ""))
    command = [compiler, "-std=c++17", "-O2", "-I", str(bundle_root() / "sandbox"),
               str(source), "-o", str(binary)]
    with tempfile.TemporaryFile() as diagnostics:
        try:
            result = subprocess.run(command, cwd=stage, stdin=subprocess.DEVNULL, stdout=diagnostics,
                                    stderr=subprocess.STDOUT, timeout=60)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"{role}编译超时（60 秒）") from exc
        if result.returncode:
            raise RuntimeError(f"{role}编译失败（{result.returncode}）{_diagnostic(diagnostics)}")
    return [str(binary)]


def _diagnostic(stream, limit: int = 8192) -> str:
    stream.seek(max(0, stream.seek(0, os.SEEK_END) - limit))
    return stream.read().decode("utf-8", errors="replace").strip()


def _input_preview(path: Path | None, limit: int = 1500) -> str:
    if path is None or not path.is_file():
        return ""
    data = path.read_bytes()
    if not data:
        return ""
    text = data[:limit].decode("utf-8", errors="replace")
    if len(data) > limit:
        text += "\n…(输入已截断，仅保留开头)"
    return text


def _archive_member(archive: zipfile.ZipFile, path: Path, name: str) -> tuple[int, str]:
    """Hash the bytes being archived, keeping large test cases out of memory."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source, archive.open(name, "w", force_zip64=True) as member:
        while block := source.read(1024 * 1024):
            member.write(block)
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


def _host_memory_mb() -> int:
    """Largest practical address-space ceiling for local kit processes on this machine."""
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page = os.sysconf("SC_PAGE_SIZE")
        if isinstance(pages, int) and isinstance(page, int) and pages > 0 and page > 0:
            # Leave ~512MB for the worker/OS; RLIMIT_AS is virtual memory, not a reservation.
            return max(1024, pages * page // (1024 * 1024) - 512)
    except (AttributeError, OSError, ValueError):
        pass
    return 8192


def _generation_memory_mb(requested: int | None) -> int:
    """Kit generation should not be capped by contestant memory_limit_mb (often 256/1024)."""
    return max(requested or DEFAULT_MEMORY_LIMIT_MB, _host_memory_mb())


def _failure(label: str, status: str, stderr, input_path: Path | None) -> str:
    """Keep the program's own text and, for a checker, the input it rejected."""
    parts = [f"{label} {status}。", _diagnostic(stderr)]
    preview = _input_preview(input_path)
    if preview and input_path is not None:
        parts.append("--- 当时读到的输入（开头） ---\n" + preview)
    return "\n".join(part for part in parts if part)


def _run(command, label, stage, input_path, output_path, timeout, memory_mb, env):
    """Connect files directly to stdio, retaining the exact bytes the validator saw."""
    with ExitStack() as files:
        stdin = files.enter_context(input_path.open("rb")) if input_path else subprocess.DEVNULL
        stdout = files.enter_context(output_path.open("wb")) if output_path else subprocess.DEVNULL
        stderr = files.enter_context(tempfile.TemporaryFile())
        memory_bytes = memory_mb * 1024 * 1024
        options = {}
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            job = limits._win_create_mem_job(memory_bytes)
            if not job:
                raise RuntimeError(f"{label} 无法启用 {memory_mb} MB 的内存限制")
            files.callback(ctypes.windll.kernel32.CloseHandle, job)
            # Popen closes the initial thread handle. Resume the process once it is in
            # the memory job, so even a tiny native solver cannot exit before assignment.
            options["creationflags"] = 0x00000004  # CREATE_SUSPENDED
            resume = ctypes.windll.ntdll.NtResumeProcess
            resume.argtypes = [wintypes.HANDLE]
            resume.restype = wintypes.LONG
        else:
            import resource

            _, inherited_limit = resource.getrlimit(resource.RLIMIT_AS)
            if inherited_limit != resource.RLIM_INFINITY:
                memory_bytes = min(memory_bytes, inherited_limit)

            def set_memory_limit():
                resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))

            options["preexec_fn"] = set_memory_limit
        with subprocess.Popen(command, cwd=stage, stdin=stdin, stdout=stdout, stderr=stderr,
                              env=env, **options) as process:
            try:
                if os.name == "nt":
                    if not limits._win_assign_to_job(job, process.pid):
                        raise RuntimeError(f"{label} 无法应用 {memory_mb} MB 的内存限制")
                    if resume(int(process._handle)) != 0:
                        raise RuntimeError(f"{label} 无法启动受限进程")
                result = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(_failure(label, f"超时（{timeout:g} 秒）", stderr, input_path)) from exc
            finally:
                if process.poll() is None:
                    process.kill()
        if result:
            raise RuntimeError(_failure(label, f"退出码 {result}，内存上限 {memory_mb} MB", stderr, input_path))


def generate_local(*, standard_source: str, language: str, machine_range: dict, allocations: list[dict],
                   generator: Path, validator: Path, work_dir: Path, checker: Path | None = None) -> dict:
    """Write data.zip only after every allocated case passes its validator and standard.

    The caller supplies an empty temporary directory. Programs run with the local user's
    permissions. Generator flags and the GET_DATA_CATEGORY environment variable encode
    the requested case, while range.json in the working directory carries the constraints.
    """
    spec = MachineRange.model_validate(machine_range)
    plan = AllocationPlan(total_files=spec.count, allocations=allocations)
    counts = {item.category: item.count for item in plan.allocations}
    boundary = counts.get("boundary", 0)
    if bool(boundary) != bool(spec.edge_cases) or boundary < len(spec.edge_cases):
        raise ValueError("边界类型与 boundary 配额不匹配")
    if language not in {"cpp", "python"} or not standard_source.strip():
        raise ValueError("需要 cpp 或 python 标准程序源码")
    if not work_dir.is_dir() or any(work_dir.iterdir()):
        raise ValueError("work_dir 必须是空目录")
    memory = _generation_memory_mb(spec.memory_limit_mb)
    contest_timeout = (spec.time_limit_ms or DEFAULT_TIME_LIMIT_MS) / 1000
    # Local .out generation is not a contest judge. Stress cases (often 1e6 lines)
    # routinely exceed a 5s problem limit on this machine.
    def case_timeout(category: str, role: str) -> float:
        if role == "standard" or category == "stress":
            return max(contest_timeout, 120)
        return max(contest_timeout, 30)
    cases = []
    first_input = {}
    requested_types = Counter()
    with tempfile.TemporaryDirectory(dir=work_dir) as temporary:
        stage = Path(temporary).resolve()
        range_payload = spec.model_dump(exclude_none=True)
        range_payload["memory_limit_mb"] = memory
        (stage / "range.json").write_text(
            json.dumps(range_payload, ensure_ascii=False), encoding="utf-8")
        std_source = stage / ("std.cpp" if language == "cpp" else "std.py")
        std_source.write_bytes(standard_source.encode("utf-8"))
        with call_chain.span("kit.prepare"):
            generator_source, generator_hash = _snapshot(generator, "generator", stage)
            validator_source, validator_hash = _snapshot(validator, "validator", stage)
            gen_cmd = _program(generator_source, "generator", stage)
            val_cmd = _program(validator_source, "validator", stage)
            std_cmd = _program(std_source, "standard", stage)
            checker_cmd = None
            if checker is not None:
                checker_file, _ = _snapshot(checker, "checker", stage)
                checker_cmd = _program(checker_file, "checker", stage)
        input_path = stage / "case.in"
        output_path = stage / "case.out"
        answer_path = stage / "case.ans"
        archive = stage / "cases.zip"
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as data_zip:
            for allocation in plan.allocations:
                category = allocation.category
                env = {**os.environ, "GET_DATA_CATEGORY": category}
                for offset in range(allocation.count):
                    index = len(cases)
                    number = index + 1
                    kind = spec.edge_cases[offset % len(spec.edge_cases)] if category == "boundary" else category
                    flags = ["--seed", str(index), "--type", kind, "--index", str(index), "--count", str(spec.count)]
                    label = f"第 {number} 组（{category}/{kind}）"
                    steps = case_steps(
                        generator=gen_cmd, validator=val_cmd, solution=std_cmd, checker=checker_cmd,
                        flags=flags, input_path=input_path, output_path=output_path, answer_path=answer_path,
                    )
                    with call_chain.span("batch.case", index=number) as case:
                        for step in steps:
                            if step.phase == "checker":
                                shutil.copyfile(output_path, answer_path)
                            timeout_role = "standard" if step.phase in {"solution", "checker"} else step.phase
                            case.set_attribute("phase", step.phase)
                            _run(step.command, label + step.title, stage, step.stdin, step.stdout,
                                 case_timeout(category, timeout_role), memory, env)
                        case.set_attribute("phase", "archive")
                        input_bytes, input_hash = _archive_member(data_zip, input_path, f"{number}.in")
                        output_bytes, output_hash = _archive_member(data_zip, output_path, f"{number}.out")
                    first_number = first_input.setdefault(input_hash, number)
                    requested_types[kind] += 1
                    cases.append({"file_number": number, "index": index, "seed": index, "category": category,
                                  "type": kind, "input_validated": True, "standard_completed": True,
                                  "input_bytes": input_bytes, "output_bytes": output_bytes,
                                  "input_sha256": input_hash, "output_sha256": output_hash,
                                  "duplicate_of": first_number if first_number != number else None})
        archive.replace(work_dir / "data.zip")
    return {"count": len(cases), "validated_inputs": len(cases), "standard_outputs": len(cases),
            "unique_inputs": len(first_input),
            "requested_types": dict(requested_types), "category_counts": counts, "cases": cases,
            "generator_sha256": generator_hash, "validator_sha256": validator_hash}
