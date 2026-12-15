"""Portable input for a local run, pinned to one reviewed Web plan."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import time
import zlib
from contextlib import nullcontext
from pathlib import Path
from typing import Literal
from uuid import UUID
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from pydantic import ValidationError

from server.web.schemas import Input, Materials, PositiveVersion
from server.web.workflow.contracts import DataPlan, Digest
from server.web.workflow.range_contract import MachineRange


_USAGE = """在已安装本项目的可信本机上运行，将 --kit 的值换成实际下载文件名：

get-data gen-kit --kit generation-kit.zip --generator gen.py --validator validate.py --out result

从本项目源码根目录也可把 get-data 换为 python main.py。

标程位于 std.py 或 std.cpp。problem.json 保存题目资料，plan.json 保存已批准的分配和约束引用。
请自备与本题匹配的单文件生成器和校验器（Python 或 C++17），使用 C++ 时需要 g++。
生成器在含 range.json 的工作目录中运行，接收 --seed、--type、--index、--count，向标准输出写一组输入。
index 和 seed 从 0 开始。GET_DATA_CATEGORY 环境变量给出类别，boundary 时 --type 给出具体边界名。
校验器从标准输入读取该组数据，以退出码 0 表示通过。标程从标准输入读取数据，向标准输出写答案。
程序以本机用户权限运行。全部组通过后，在新的 result 目录交付 data.zip 和逐组记录 report.json。
"""


class KitManifest(Input):
    format: Literal["get-data.generation-kit.v1"] = "get-data.generation-kit.v1"
    run_id: UUID
    input_revision: PositiveVersion
    plan_revision: PositiveVersion
    language: Literal["cpp", "python"]
    sha256: dict[str, Digest]

    @property
    def source_name(self) -> str:
        return "std.cpp" if self.language == "cpp" else "std.py"


def _json(data: object) -> bytes:
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def build_generation_kit(*, run_id: str, input_revision: int, plan_revision: int,
                         materials: dict, machine_range: dict, plan: dict, goal: str) -> bytes:
    revision = Materials.model_validate(materials)
    accepted = DataPlan.model_validate(plan)
    if accepted.machine_range is None or accepted.machine_range != MachineRange.model_validate(machine_range):
        raise ValueError("批准方案与 range.json 不一致")
    manifest = KitManifest(run_id=UUID(run_id), input_revision=input_revision, plan_revision=plan_revision,
                           language=revision.language, sha256={})
    members = {
        "README.txt": _USAGE.encode("utf-8"),
        manifest.source_name: revision.standard_source.encode("utf-8"),
        "problem.json": _json({**revision.model_dump(exclude={"standard_source"}), "goal": goal}),
        "plan.json": _json(accepted.model_dump(exclude={"machine_range"}, exclude_none=True)),
        "range.json": _json(accepted.machine_range.model_dump(exclude_none=True)),
    }
    manifest.sha256 = {name: hashlib.sha256(data).hexdigest() for name, data in members.items()}
    members["manifest.json"] = _json(manifest.model_dump(mode="json"))
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, data in members.items():
            # Fixed timestamps keep a second download of the same revision byte-identical.
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    return stream.getvalue()


_MAX_BYTES = 4 * 1024 * 1024


def _read_kit(payload: bytes) -> tuple[KitManifest, str, DataPlan]:
    try:
        with ZipFile(io.BytesIO(payload)) as archive:
            members = archive.infolist()
            if (len(members) != 6 or sum(item.file_size for item in members) > _MAX_BYTES
                    or any(item.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or item.flag_bits & 1
                           for item in members)):
                raise ValueError("工具包格式或大小超出支持范围")
            manifest_data = json.loads(archive.read("manifest.json"))
            if manifest_data.get("format") != "get-data.generation-kit.v1":
                raise ValueError("工具包版本不受支持")
            manifest = KitManifest.model_validate(manifest_data)
            names = {manifest.source_name, "problem.json", "plan.json", "range.json", "README.txt"}
            if set(archive.namelist()) != names | {"manifest.json"} or set(manifest.sha256) != names:
                raise ValueError("工具包文件清单不完整")
            entries = {name: archive.read(name) for name in names}
        for name, data in entries.items():
            if hashlib.sha256(data).hexdigest() != manifest.sha256[name]:
                raise ValueError(f"工具包文件校验失败：{name}")
        plan_data = json.loads(entries["plan.json"])
        plan = DataPlan.model_validate({**plan_data, "machine_range": json.loads(entries["range.json"])})
        if plan.machine_range is None:
            raise ValueError("工具包缺少机器方案")
        return manifest, entries[manifest.source_name].decode("utf-8"), plan
    except (BadZipFile, ValidationError, UnicodeError, KeyError, TypeError, AttributeError, EOFError,
            RecursionError, zlib.error) as error:
        raise ValueError("工具包损坏或字段不符合约定，请重新下载") from error


def run_generation_kit(kit: Path, generator: Path, validator: Path, output: Path, *, trace_dir: Path | None = None) -> Path:
    from agent import call_chain
    from agent.trace import trace_context
    from utils.run_trace import run_traceparent

    sink = nullcontext()
    if trace_dir is not None:
        sink_file = (trace_dir / "call_chain.jsonl").resolve()
        if trace_dir.resolve().is_relative_to(output.resolve()) or any(
            sink_file == path.resolve() for path in (kit, generator, validator, output)
        ):
            raise ValueError("链路目录须与待发布的结果目录分开")
        sink = trace_context(path=trace_dir / "agent_trace.jsonl")
    with sink:
        started = time.time_ns()
        try:
            if output.exists() or output.is_symlink():
                raise ValueError(f"输出目录已存在，请指定新目录：{output}")
            with kit.open("rb") as source:
                payload = source.read(_MAX_BYTES + 1)
            if len(payload) > _MAX_BYTES:
                raise ValueError("工具包超过 4 MiB")
            manifest, standard_source, plan = _read_kit(payload)
        except BaseException:
            # Only a completely validated kit may select a remote parent.
            with call_chain.span("cli.gen_kit", start_time_ns=started):
                raise
        with call_chain.span("cli.gen_kit", parent_traceparent=run_traceparent(manifest.run_id), start_time_ns=started,
                             input_revision=manifest.input_revision, plan_revision=manifest.plan_revision):
            return _execute_kit(manifest, standard_source, plan, payload, generator, validator, output)


def _execute_kit(manifest: KitManifest, standard_source: str, plan: DataPlan, payload: bytes,
                 generator: Path, validator: Path, output: Path) -> Path:
    from .kit_execution import generate_local

    assert plan.machine_range is not None
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".get-data-", dir=output.parent) as temporary:
        staging = Path(temporary)
        work = staging / "work"
        work.mkdir()
        stats = generate_local(standard_source=standard_source, language=manifest.language,
                               machine_range=plan.machine_range.model_dump(exclude_none=True),
                               allocations=[allocation.model_dump() for allocation in plan.allocations],
                               generator=generator, validator=validator, work_dir=work)
        publish = staging / "result"
        publish.mkdir()
        data = (work / "data.zip").rename(publish / "data.zip")
        data_hash = hashlib.sha256()
        with data.open("rb") as packed:
            for chunk in iter(lambda: packed.read(1024 * 1024), b""):
                data_hash.update(chunk)
        report = {
            "format": "get-data.local-report.v1", "run_id": str(manifest.run_id),
            "input_revision": manifest.input_revision, "plan_revision": manifest.plan_revision,
            "kit_sha256": hashlib.sha256(payload).hexdigest(), "data_sha256": data_hash.hexdigest(),
            "standard_sha256": manifest.sha256[manifest.source_name],
            "verification": "逐组输入通过所提供的校验器，答案由包内标程生成。覆盖类别为生成器收到的请求。",
            **stats,
        }
        (publish / "report.json").write_bytes(_json(report))
        if output.exists() or output.is_symlink():
            raise ValueError(f"输出目录已存在：{output}")
        publish.rename(output)
    return output
