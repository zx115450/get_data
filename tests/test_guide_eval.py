import json
import sys
from subprocess import run

import pytest

from knowledge.guide_search import search_guides, verified_references
from server.web.evaluate import human_metrics, retrieval_benchmark


def test_all_gold_passages_and_abstentions():
    report = retrieval_benchmark()
    assert report["passed"] == len(report["cases"]) == 15
    hit = search_guides("孤立点")[0]
    ref = f"{hit.source}/{hit.anchor}@{hit.revision[:12]}"
    header = f"[指南 {ref} · {hit.title}]\n"
    assert verified_references({"history": [{"content": header + hit.text}, {"content": header + hit.text}]}) == [ref]
    assert verified_references({"question": header + "编造的引用"}) == []
    # Importing the public index must not initialize the private local model or embedding provider.
    result = run([sys.executable, "-c", "import sys, knowledge.guide_search; assert 'agent.llm' not in sys.modules"])
    assert result.returncode == 0


def test_labeled_rates_preserve_unknown_denominators_and_reject_duplicate_labels(tmp_path):
    file = tmp_path / "reviews.jsonl"
    row = dict(case_id="a", model_version="m", prompt_revision="1" * 64, task_success=True, claims=3, unsupported_claims=1)
    second = {**row, "case_id": "b", "task_success": False, "claims": 0, "unsupported_claims": 0}
    third = {**second, "model_version": "next"}
    file.write_text("\n".join(map(json.dumps, (row, second, third))), encoding="utf-8")
    first, unknown = human_metrics(file)
    assert first["task_success_rate"] == 0.5 and first["unsupported_claim_rate"] == 1 / 3
    assert unknown["unsupported_claim_rate"] is None
    for invalid in (row, {**row, "case_id": "c", "claims": 0}):
        file.write_text("\n".join(map(json.dumps, (row, invalid))), encoding="utf-8")
        with pytest.raises(ValueError):
            human_metrics(file)
