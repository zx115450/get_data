"""Section-level retrieval over the public, packaged contest authoring guides."""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files


@dataclass(frozen=True)
class Passage:
    source: str
    revision: str
    document: str
    anchor: str
    title: str
    text: str

    @property
    def reference(self) -> str:
        return f"{self.source}/{self.anchor}@{self.revision[:12]}"


_SOURCES = ("inputs", "graphs", "checking")
_ALIASES = {"unreachable": "不可达", "走不到终点": "不可达", "到不了终点": "不可达", "最短路": "路径 可达", "没有路": "不可达", "断开的图": "不连通图",
            "parallel edges": "重边", "多条边连接同一对点": "重边", "self loop": "自环",
            "stack overflow": "树 深度", "爆栈": "树 深度", "清空数组": "多测 跨组状态",
            "多测": "多组输入", "validator": "输入校验器", "验数据": "输入校验器",
            "浮点数": "浮点误差", "精度": "浮点误差", "对拍": "交叉验证", "爆 int": "整数溢出",
            "duplicates": "重复值", "倒序": "降序 排列", "越界": "范围 端点"}
_WORDS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
_GENERIC = frozenset("输入 输出 检查 情况 如何 可以 是否 测例 合法 确认 中的 给出 题面 允许 覆盖".split())


def _terms(text: str) -> Counter:
    counts = Counter()
    for word in _WORDS.findall(unicodedata.normalize("NFKC", text).lower()):
        if word.isascii():
            if len(word) > 1:
                counts[word] += 1
        else:
            counts.update(word[i:i + 2] for i in range(len(word) - 1))
            if len(word) == 1:
                counts[word] += 1
    return Counter({term: count for term, count in counts.items() if term not in _GENERIC})


@lru_cache(maxsize=len(_SOURCES))
def source_document(source: str) -> tuple[str, str]:
    if source not in _SOURCES:
        raise KeyError(source)
    text = files("knowledge").joinpath("guides", source + ".md").read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), text


def document_passages(source: str, revision: str, text: str) -> Iterator[Passage]:
    header, *sections = text.strip().split("\n## ")
    for section in sections:
        heading, content = section.split("\n", 1)
        anchor, title = heading.split(" | ", 1)
        yield Passage(source, revision, header[2:].strip(), anchor, title, content.strip())


@lru_cache(maxsize=1)
def _index():
    rows = []
    frequency = Counter()
    for source in _SOURCES:
        revision, text = source_document(source)
        for passage in document_passages(source, revision, text):
            words = _terms(passage.title + " " + passage.text)
            frequency.update(words.keys())
            rows.append((passage, words, _terms(passage.title)))
    weights = {term: 1 + math.log((len(rows) + 1) / (df + 1)) for term, df in frequency.items()}
    vectors = []
    for passage, words, title in rows:
        vector = {word: (1 + math.log(n)) * weights[word] for word, n in words.items()}
        norm = math.sqrt(sum(weight * weight for weight in vector.values()))
        vectors.append((passage, vector, norm, title))
    return weights, vectors


def search_guides(query: str, limit: int = 3) -> list[Passage]:
    """Retrieve by sparse TF–IDF cosine, then rerank candidates by title matches."""
    normalized = unicodedata.normalize("NFKC", query).lower()
    expanded = " ".join([normalized, *(value for alias, value in _ALIASES.items() if alias in normalized)])
    weights, vectors = _index()
    query_vector = {word: weights[word] for word in _terms(expanded) if word in weights}
    # Unknown terms still count in the query norm. One generic overlap should not
    # outweigh an otherwise unrelated question.
    unknown = len(_terms(normalized).keys() - weights.keys())
    norm = math.sqrt(sum(weight * weight for weight in query_vector.values()) + unknown * 2)
    if not norm:
        return []
    candidates = []
    for passage, vector, doc_norm, title in vectors:
        similarity = sum(weight * vector.get(word, 0) for word, weight in query_vector.items()) / (norm * doc_norm)
        if similarity >= 0.10:
            candidates.append((similarity, passage, title))
    candidates.sort(key=lambda row: -row[0])
    shortlist = candidates[:max(6, limit * 2)]
    shortlist.sort(key=lambda row: -(row[0] + 0.09 * sum(query_vector[word] for word in row[2] if word in query_vector) / norm))
    return [passage for _, passage, _ in shortlist[:limit]]


def _citation_strings(payload: object) -> Iterator[str]:
    pending = [payload]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, str) and "[指南 " in value:
            yield value


_CITATION_HEADER = re.compile(r"\[指南 ([a-z][a-z0-9_-]{0,63})/[a-z][a-z0-9_-]{0,63}@([a-f0-9]{12}) · [^\n\r\]]{1,160}\]\n")
MAX_HISTORICAL_LOOKUPS = 16


def cited_versions(payload: object) -> list[tuple[str, str]]:
    """Bound historical lookups even if a submitted text mentions many different versions."""
    versions = {}
    for value in _citation_strings(payload):
        for hit in _CITATION_HEADER.finditer(value):
            versions[hit.groups()] = None
            if len(versions) == MAX_HISTORICAL_LOOKUPS:
                return list(versions)
    return list(versions)


def verified_passages(payload: object, candidates: Iterable[Passage] | None = None) -> list[Passage]:
    """Match both the citation header and the exact original passage."""
    strings = list(_citation_strings(payload))
    if not strings:
        return []
    if candidates is None:
        candidates = (passage for passage, *_ in _index()[1])
    matches = []
    for passage in candidates:
        excerpt = f"[指南 {passage.reference} · {passage.title}]\n{passage.text}"
        if any(excerpt in value for value in strings):
            matches.append(passage)
    return matches


def verified_references(payload: object) -> list[str]:
    return [passage.reference for passage in verified_passages(payload)]
