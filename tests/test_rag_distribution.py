import json
import runpy
import sys
from pathlib import Path
from types import ModuleType

from knowledge import few_shots_rag as rag


def test_legacy_corpus_remains_readable_and_updates_stay_in_cache(tmp_path, monkeypatch):
    seed = tmp_path / "data" / "few_shots_rag_corpus.json"
    seed.parent.mkdir()
    seed.write_text(json.dumps({"model": "old", "items": [
        {"key": "legacy", "source": "job", "content": "previous private source"}
    ]}), encoding="utf-8")
    before = seed.read_bytes()
    monkeypatch.setattr(rag, "_SEED_FILE", seed)
    monkeypatch.setattr(rag, "_CACHE_DIR", tmp_path / "user-cache")
    monkeypatch.setattr(rag, "_CORPUS_FILE", rag._CACHE_DIR / seed.name)
    assert rag._load_corpus()["items"][0]["key"] == "legacy"
    assert rag.set_corpus_item_disabled("legacy", True)["disabled"]
    assert json.loads(rag._CORPUS_FILE.read_text(encoding="utf-8"))["items"][0]["disabled"]
    assert seed.read_bytes() == before


def test_packager_stages_only_code_templates_even_if_local_data_contains_jobs(tmp_path, monkeypatch):
    spec = Path(__file__).resolve().parents[1] / "packaging" / "get_data.spec"
    local_data = tmp_path / "data"
    local_data.mkdir()
    private = "private-operator-value"
    (local_data / "few_shots_rag_corpus.json").write_text(private, encoding="utf-8")
    (local_data / "imported.json").write_text(private, encoding="utf-8")
    monkeypatch.setenv("LLM_EMBEDDING_MODEL", private)
    hooks = ModuleType("PyInstaller.utils.hooks")
    hooks.collect_data_files = hooks.copy_metadata = hooks.collect_submodules = lambda *args, **kwargs: []
    monkeypatch.setitem(sys.modules, hooks.__name__, hooks)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    inputs = []

    def analysis(*args, datas, **kwargs):
        from types import SimpleNamespace

        inputs.extend(Path(source) for source, target in datas if target == "data")
        return SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])

    runpy.run_path(str(spec), init_globals={
        "SPECPATH": tmp_path / "packaging", "workpath": tmp_path / "build", "Analysis": analysis,
        "EXE": lambda *a, **k: None, "PYZ": lambda *a: None, "COLLECT": lambda *a, **k: None,
    })
    seed, = inputs
    assert seed.is_relative_to(tmp_path / "build")
    serialized = seed.read_text(encoding="utf-8")
    items = json.loads(serialized)["items"]
    assert {item["key"]: item["content"] for item in items} == rag._TEMPLATE_CONTENT
    assert all(item["source"] == "template" and item["embedding"] is None for item in items)
    assert private not in serialized and (local_data / seed.name).read_text(encoding="utf-8") == private
