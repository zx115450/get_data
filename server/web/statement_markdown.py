"""Export problem materials as OJ-style Markdown (Luogu / Hydro compatible headings).

Section mapping (platform → Markdown):
  title                  → # 标题
  statement (描述)       → ## 题目描述
  input_description      → ## 输入格式
  output_description     → ## 输出格式
  samples peeled from statement / Hydro ```inputN / ```outputN → ## 样例 #k
  hint peeled from statement → ## 提示
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_HYDRO_FENCE = re.compile(
    r"```(?:input|output|in|out)(\d*)\s*\n(.*?)```",
    re.IGNORECASE | re.DOTALL,
)
_SAMPLE_BLOCK = re.compile(
    r"(?m)^(#{1,3}\s*)?(样例\s*#?\s*\d*|样例输入|样例输出|输入样例|输出样例|Sample\s*Input|Sample\s*Output|"
    r"Input\s*#?\s*\d*|Output\s*#?\s*\d*)\s*$",
    re.IGNORECASE,
)
_HINT_HEAD = re.compile(
    r"(?m)^(#{1,3}\s*)?(提示|说明|Hint|Notes?)\s*$",
    re.IGNORECASE,
)
_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


@dataclass(frozen=True)
class SamplePair:
    index: int
    input_text: str
    output_text: str


@dataclass(frozen=True)
class ParsedStatement:
    body: str
    samples: tuple[SamplePair, ...]
    hint: str


def safe_filename(title: str, *, fallback: str = "problem") -> str:
    stem = _UNSAFE_NAME.sub("_", (title or "").strip()) or fallback
    stem = stem.strip(" ._")[:80] or fallback
    return f"{stem}.md"


def parse_embedded_statement(statement: str) -> ParsedStatement:
    """Peel Hydro fences and trailing 样例/提示 blocks out of 题面正文."""
    text = statement or ""
    samples: list[SamplePair] = []
    hint = ""

    hydro = _extract_hydro(text)
    if hydro is not None:
        text, samples = hydro

    hint_split = _HINT_HEAD.search(text)
    if hint_split is not None:
        hint = text[hint_split.end():].strip()
        text = text[: hint_split.start()].rstrip()

    if not samples:
        sample_split = _SAMPLE_BLOCK.search(text)
        if sample_split is not None and sample_split.start() > 0:
            sample_region = text[sample_split.start():]
            text = text[: sample_split.start()].rstrip()
            samples = _parse_sample_region(sample_region)

    return ParsedStatement(body=text.strip(), samples=tuple(samples), hint=hint)


def build_problem_markdown(*, title: str, materials: dict) -> str:
    """Assemble OJ Markdown from title + materials snapshot."""
    statement = str(materials.get("statement") or "").strip()
    input_desc = str(materials.get("input_description") or "").strip()
    output_desc = str(materials.get("output_description") or "").strip()
    parsed = parse_embedded_statement(statement)

    parts: list[str] = [f"# {title.strip() or '未命名题目'}"]
    if parsed.body:
        parts.extend(("", "## 题目描述", "", parsed.body))
    if input_desc:
        parts.extend(("", "## 输入格式", "", input_desc))
    if output_desc:
        parts.extend(("", "## 输出格式", "", output_desc))
    for sample in parsed.samples:
        parts.extend(("", f"## 样例 #{sample.index}", "", "### 样例输入", sample.input_text or "",
                       "", "### 样例输出", sample.output_text or ""))
    if parsed.hint:
        parts.extend(("", "## 提示", "", parsed.hint))
    return "\n".join(parts).rstrip() + "\n"


def export_meta(*, title: str, problem_id, revision: int) -> dict:
    filename = safe_filename(title)
    path = f"/api/v1/problems/{problem_id}/revisions/{revision}/statement.md"
    return {"download_path": path, "filename": filename, "revision": revision}


def _extract_hydro(text: str) -> tuple[str, list[SamplePair]] | None:
    matches = list(_HYDRO_FENCE.finditer(text))
    if not matches:
        return None
    inputs: dict[int, str] = {}
    outputs: dict[int, str] = {}
    for match in matches:
        kind = match.group(0).lstrip("`").split("\n", 1)[0].lower()
        index = int(match.group(1) or "1")
        body = match.group(2).rstrip("\n")
        if kind.startswith("input") or kind.startswith("in"):
            inputs[index] = body
        else:
            outputs[index] = body
    cleaned = _HYDRO_FENCE.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    indexes = sorted(set(inputs) | set(outputs))
    samples = [
        SamplePair(index=i, input_text=inputs.get(i, ""), output_text=outputs.get(i, ""))
        for i in indexes
    ]
    return cleaned, samples


def _parse_sample_region(region: str) -> list[SamplePair]:
    """Best-effort parse of Luogu-style 样例 #n / 样例输入 / 样例输出 blocks."""
    lines = region.splitlines()
    samples: list[SamplePair] = []
    current_index = 1
    mode: str | None = None
    buf: list[str] = []
    pending_in = ""
    pending_out = ""

    def flush_buf():
        nonlocal buf, pending_in, pending_out, mode
        text = "\n".join(buf).rstrip("\n")
        buf = []
        if mode == "in":
            pending_in = text
        elif mode == "out":
            pending_out = text
        mode = None

    def commit():
        nonlocal pending_in, pending_out, current_index
        if pending_in or pending_out:
            samples.append(SamplePair(current_index, pending_in, pending_out))
            pending_in = pending_out = ""
            current_index = len(samples) + 1

    for line in lines:
        head = _SAMPLE_BLOCK.match(line)
        if head is not None:
            flush_buf()
            label = re.sub(r"^#+\s*", "", line).strip().casefold()
            number = re.search(r"(\d+)", label)
            if number and ("样例" in label or "sample" in label) and "输入" not in label and "输出" not in label and "input" not in label and "output" not in label:
                commit()
                current_index = int(number.group(1))
                continue
            if "输入" in label or "input" in label:
                mode = "in"
            elif "输出" in label or "output" in label:
                mode = "out"
            continue
        if mode is not None:
            buf.append(line)
    flush_buf()
    commit()
    return samples
