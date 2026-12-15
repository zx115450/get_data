from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import select

from server.web.app import create_app
from server.web.metrics import main, read_prices
from server.web.models import AskTurn, Message, ModelConfigRevision, PlanningCall, Run, RunEvent, StageAttempt
from test_web_postgres import ORIGIN, _login, _workspace, web_db


@pytest.mark.parametrize("args", [
    ["--since", "2026-03-01"], ["--until", "x"],
    ["--since", "2026-03-01T12:00Z", "--until", "2026-03-01T20:00+08:00"],
])
def test_rejects_invalid_or_naive_windows_before_reading_database(args):
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2


@pytest.mark.parametrize("data", [
    '{"currency":"USD","revisions":{"01":{"input_per_million":1,"output_per_million":1}}}',
    '{"currency":"USD","revisions":{"1":{"input_per_million":1,"output_per_million":-1}}}',
    '{"currency":"USD","revisions":{"1":{"input_per_million":1,"output_per_million":"NaN"}}}',
    '{"currency":"USD","currency":"EUR","revisions":{}}',
    '{"currency":"USD","revisions":{"1":{"input_per_million":1}}}',
])
def test_rejects_ambiguous_or_incomplete_prices(tmp_path, data):
    path = tmp_path / "rates.json"
    path.write_text(data)
    with pytest.raises(ValueError):
        read_prices(path)


def test_prices_keep_decimal_precision(tmp_path):
    path = tmp_path / "rates.json"
    path.write_text('{"currency":"USD","revisions":{"1":{"input_per_million":0.123456789012,"output_per_million":0}}}')
    rates = read_prices(path).revisions["1"]
    assert rates.input_per_million == Decimal("0.123456789012") and rates.output_per_million == 0


def test_metrics_cli_measures_real_rows_without_private_payloads(web_db, tmp_path):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        problem_id, conversation_id = _workspace(client, actor)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    common = dict(owner_id=UUID(actor["id"]), conversation_id=UUID(conversation_id), problem_id=UUID(problem_id),
                  input_revision=1)
    private = "PRIVATE-PAYLOAD-FROM-TEST"
    with sessions.begin() as db:
        cfg = db.scalar(select(ModelConfigRevision.id))
        other = ModelConfigRevision(provider="fixture", model="no-model", max_calls=1, max_output_tokens=100)
        db.add(other)
        db.flush()
        for seq in range(1, 8):
            db.add(Message(conversation_id=common["conversation_id"], seq=seq, role="assistant" if seq == 2 else "user",
                           created_at=start + timedelta(milliseconds=1200), blocks=[{"type": "text", "text": private}]))
        db.flush()
        db.add_all([
            AskTurn(**common, config_revision=cfg, created_at=start, dispatched_at=start, status="completed",
                    user_seq=1, assistant_seq=2, input_tokens=10, output_tokens=20, prompt_revision="a" * 64,
                    knowledge_refs=[private]),
            AskTurn(**common, config_revision=other.id, created_at=start, dispatched_at=start, status="failed",
                    user_seq=3, total_tokens=18),
            AskTurn(**common, config_revision=cfg, created_at=start, status="queued", user_seq=4),
            AskTurn(**common, config_revision=cfg, created_at=end, status="failed", user_seq=5),
            AskTurn(**common, config_revision=cfg, created_at=start - timedelta(microseconds=1), status="failed",
                    user_seq=6),
        ])
        for status, error, call_status, duration in [
            ("PLAN_READY", None, "RETURNED", 4), ("FAILED", "MODEL_PLAN_EVIDENCE_INVALID", "RETURNED", 2),
            ("FAILED", "MODEL_PLAN_STRUCTURE_INVALID", "RETURNED", 3), ("FAILED", "MODEL_PLAN_INVALID", "RETURNED", 1),
            ("CANCELLED", None, "NOT_SENT", 0), ("WAITING_USER", None, "RESERVED", None),
        ]:
            run = Run(**common, config_revision=cfg, goal=private, status=status, stage="S2", version=2,
                      created_at=start, execution_mode="planning", planning_scope="fixture", last_event_seq=1)
            run.error_code = error
            db.add(run)
            db.flush()
            db.add(StageAttempt(run_id=run.id, number=1, stage="S2", status="COMPLETED", dependency_digest="d" * 64,
                                lease_token=uuid4(), expires_at=start))
            db.flush()
            # Provider total takes precedence over the fallback. Some compatible services omit the entire usage.
            usage = {"input_tokens": 1, "output_tokens": 2, "total_tokens": 5} if status == "PLAN_READY" else {}
            db.add(PlanningCall(run_id=run.id, attempt_no=1, status=call_status, feedback=[private],
                                knowledge_refs=[], **usage))
            if duration is not None:
                db.add(RunEvent(run_id=run.id, seq=1, run_version=2, kind="run.finished", payload={"text": private},
                                created_at=start + timedelta(seconds=duration)))
        db.add(Run(**common, goal=private, status="PREVIEW_DONE", stage="S6", version=1,
                   created_at=start, execution_mode="preview", last_event_seq=0))
        db.add(Run(**common, config_revision=cfg, goal=private, status="CANCELLED", stage="S1", version=1,
                   created_at=start, execution_mode="record_only", last_event_seq=0))

    prices = tmp_path / "prices.json"
    prices.write_text(json.dumps({"currency": "USD", "revisions": {
        str(cfg): {"input_per_million": "1.25", "output_per_million": "3.75"}}}))
    args = [sys.executable, "-m", "server.web.metrics", "--since", start.isoformat(), "--until", end.isoformat()]
    result = subprocess.run([*args, "--prices", str(prices)], capture_output=True, text=True, check=True)
    assert private not in result.stdout and actor["id"] not in result.stdout
    report = json.loads(result.stdout)
    ask, plan = report["kinds"]["ask"], report["kinds"]["plan"]
    assert ask["statuses"] == {"completed": 1, "failed": 1, "queued": 1}
    assert ask["terminal_success_rate"] == 0.5
    assert ask["duration_ms"] == {"observed": 1, "unknown_terminal": 1, "min": 1200, "mean": 1200, "max": 1200}
    assert ask["usage"] == {"calls": 2, "known_input_tokens": 10, "known_output_tokens": 20, "known_total_tokens": 48,
                            "unknown_breakdown_calls": 1, "unknown_total_calls": 0}
    assert ask["estimated_cost"] == {"total": None, "known_subtotal": "0.0000875", "priced_calls": 1,
                                     "unpriced_calls": 1, "missing_breakdown_calls": 1}
    assert ask["knowledge"] == {"with_references": 1, "without_references": 0, "unknown": 1}
    assert plan["statuses"] == {"CANCELLED": 1, "FAILED": 3, "PLAN_READY": 1, "WAITING_USER": 1}
    assert plan["terminal_success_rate"] == 0.2
    assert plan["duration_ms"] == {"observed": 5, "unknown_terminal": 0, "min": 0, "mean": 2000, "max": 4000}
    assert plan["usage"]["calls"] == 4 and plan["usage"]["known_total_tokens"] == 5
    assert plan["usage"]["unknown_total_calls"] == 3
    assert plan["estimated_cost"]["total"] is None and plan["estimated_cost"]["known_subtotal"] == "0.00000875"
    assert plan["validation_failures"] == {"evidence": 1, "structure": 1, "legacy_unclassified": 1}
    assert len(report["by_config"]) == 3 and len(report["by_prompt"]) == 3
    paid = next(g for g in report["by_config"] if g["kind"] == "ask" and g["config_revision"] == cfg)
    assert paid["estimated_cost"]["total"] == "0.0000875"
    assert next(g for g in report["by_prompt"] if g["prompt_revision"] == "a" * 64)["tasks"] == 1
    empty = json.loads(subprocess.check_output([sys.executable, "-m", "server.web.metrics",
                                                "--until", (start - timedelta(days=2)).isoformat()], text=True))
    assert empty["pricing_currency"] is None and empty["by_config"] == []
    assert empty["kinds"]["ask"]["terminal_success_rate"] is None
    assert empty["kinds"]["ask"]["estimated_cost"]["total"] is None
    assert (datetime.fromisoformat(empty["window"]["until"]) - datetime.fromisoformat(empty["window"]["since"])
            == timedelta(days=1))
