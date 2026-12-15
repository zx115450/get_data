"""Run gold retrieval cases offline and aggregate factuality labels from human review."""
import argparse
import hashlib
import json
from importlib.resources import files
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from knowledge.guide_search import search_guides, source_document
from .ask_prompt import ASK_INSTRUCTIONS, CONTEXT_INSTRUCTIONS
from .workflow.planning import SYSTEM


def retrieval_benchmark():
    raw = files("knowledge").joinpath("guide_eval.json").read_bytes()
    cases = json.loads(raw)
    outcomes = []
    for case in cases:
        hits = search_guides(case["query"])
        first = f"{hits[0].source}/{hits[0].anchor}" if hits else None
        backed = all(hit.revision == source_document(hit.source)[0] and hit.text in source_document(hit.source)[1]
                     for hit in hits)
        outcomes.append({"case_id": case["id"], "expected": case["expected"], "first": first,
                         "citations_verified": backed, "passed": first == case["expected"] and backed})
    return {"suite_revision": hashlib.sha256(raw).hexdigest(), "passed": sum(row["passed"] for row in outcomes),
            "cases": outcomes}


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    case_id: Annotated[str, Field(min_length=1, max_length=128)]
    model_version: Annotated[str, Field(min_length=1, max_length=160)]
    prompt_revision: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    task_success: bool
    claims: int = Field(ge=0)
    unsupported_claims: int = Field(ge=0)

    @model_validator(mode="after")
    def bounds(self):
        if self.unsupported_claims > self.claims:
            raise ValueError("unsupported_claims exceeds claims")
        return self


def human_metrics(path: Path):
    groups = {}
    seen = set()
    with path.open(encoding="utf-8-sig") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            try:
                review = Review.model_validate_json(raw)
            except ValueError:
                raise ValueError(f"第 {line} 行评测标注无效。") from None
            group = (review.model_version, review.prompt_revision)
            key = (*group, review.case_id)
            if key in seen:
                raise ValueError(f"第 {line} 行重复标注了同一模型及提示词版本下的样本。")
            seen.add(key)
            row = groups.setdefault(group, {"tasks": 0, "successes": 0, "claims": 0, "unsupported_claims": 0})
            row["tasks"] += 1
            row["successes"] += int(review.task_success)
            row["claims"] += review.claims
            row["unsupported_claims"] += review.unsupported_claims
    return [{**row, "model_version": model, "prompt_revision": prompt,
             "task_success_rate": row["successes"] / row["tasks"],
             "unsupported_claim_rate": row["unsupported_claims"] / row["claims"] if row["claims"] else None}
            for (model, prompt), row in sorted(groups.items())]


def main():
    parser = argparse.ArgumentParser(description="运行固定检索评测，可附加按模型和提示词版本分组的人工事实核验")
    parser.add_argument("--reviews", type=Path, help="已复核回答的 JSONL，每行一个样本")
    args = parser.parse_args()
    result = {"retrieval": retrieval_benchmark(),
              "current_prompts": {name: hashlib.sha256(value.encode()).hexdigest() for name, value in (
                  ("ask", ASK_INSTRUCTIONS), ("ask_with_note", ASK_INSTRUCTIONS + CONTEXT_INSTRUCTIONS), ("plan", SYSTEM))}}
    if args.reviews:
        try:
            result["human_review"] = human_metrics(args.reviews)
        except (OSError, ValueError) as error:
            parser.exit(2, f"无法读取评测标注。{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["retrieval"]["passed"] != len(result["retrieval"]["cases"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
