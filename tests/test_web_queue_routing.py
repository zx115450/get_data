"""Queue isolation through the real worker CLI and measurement of actual queue periods."""
import json
from datetime import datetime, timedelta, timezone
from threading import Event
from uuid import UUID

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import select

from server.web import metrics, planning_worker
from server.web.app import create_app
from server.web.ask_worker import AskWorker
from server.web.models import AskTurn, Message, ModelConfigRevision, Run, RunEvent
from test_web_postgres import ORIGIN, PREFIX, _login, _workspace, _write, web_db


@pytest.mark.parametrize("selected", ["ask", "plan"])
def test_continuous_consumer_only_ticks_selected_queue(selected):
    stopping, called = Event(), []

    def tick():
        called.append(selected)
        stopping.set()
        return True

    def other():
        pytest.fail("polled an unselected queue")

    plan, ask = (tick, other) if selected == "plan" else (other, tick)
    planning_worker.serve_queues(plan, ask, stopping, queue=selected)
    assert called == [selected]


def test_worker_cli_isolates_queues_and_preserves_default_once_order(web_db, monkeypatch):
    settings, sessions = web_db
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="fixture", max_calls=1, max_output_tokens=256))
    monkeypatch.setattr(planning_worker, "AskWorker",
                        lambda sessions, settings: AskWorker(sessions, lambda req: iter(["测试回答"])))
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conv = _workspace(client, actor)
        cfg = client.get(PREFIX + "/planning-config").json()
        auth = {"config_revision": cfg["id"], "input_revision": 1, "acknowledge_external_model": True}
        base = f"/conversations/{conv}"
        ask = base + "/ask"

        def submit_pair():
            run = _write(client, actor["csrf_token"], base + "/planning-runs",
                         {**auth, "scope_version": cfg["scope_version"], "goal": "测试规划"})
            assert run.status_code == 201
            assert _write(client, actor["csrf_token"], ask, {**auth, "text": "测试提问"}).status_code == 201
            return PREFIX + "/runs/" + run.json()["id"]

        run = submit_pair()
        planning_worker.main(["--queue", "ask", "--once"])
        assert client.get(run).json()["status"] == "QUEUED"
        assert client.get(PREFIX + ask + "/latest").json()["status"] == "completed"
        assert _write(client, actor["csrf_token"], ask, {**auth, "text": "第二个提问"}).is_success
        planning_worker.main(["--once"])  # Default processes at most one unit, Plan first.
        assert client.get(run).json()["status"] == "WAITING_USER"
        assert client.get(PREFIX + ask + "/latest").json()["status"] == "queued"
        planning_worker.main(["--queue", "plan", "--once"])  # Empty Plan queue never falls through.
        assert client.get(PREFIX + ask + "/latest").json()["status"] == "queued"
        planning_worker.main(["--once"])
        assert client.get(PREFIX + ask + "/latest").json()["status"] == "completed"


def test_queue_report_excludes_human_and_model_wait_and_observes_live_backlog(web_db, capsys):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        problem, conv = _workspace(client, actor)
    begin = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = begin + timedelta(minutes=5)
    args = ["--queues", "--since", begin.isoformat(), "--until", end.isoformat()]
    metrics.main(args)
    empty = json.loads(capsys.readouterr().out)["queues"]["by_queue"]
    assert set(empty) == {"ask", "plan"}
    for lane in empty.values():
        assert lane == {
            "queued": 0, "oldest_known_age_ms": None, "unknown_age": 0,
            "claim_wait_ms": {"observed": 0, "unknown": 0, "p95": None},
        }
    identity = dict(owner_id=UUID(actor["id"]), problem_id=UUID(problem), conversation_id=UUID(conv), input_revision=1)
    with sessions.begin() as db:
        cfg = db.scalar(select(ModelConfigRevision.id))
        for seq in (1, 2, 3):
            db.add(Message(conversation_id=UUID(conv), seq=seq, role="user", blocks=[]))
        db.flush()
        db.add_all([
            AskTurn(**identity, config_revision=cfg, user_seq=1, status="failed",
                    created_at=begin - timedelta(seconds=3), claimed_at=begin),
            AskTurn(**identity, config_revision=cfg, user_seq=2, status="queued", created_at=end),
            AskTurn(**identity, config_revision=cfg, user_seq=3, status="failed", created_at=begin, claimed_at=end),
        ])
        run = Run(**identity, config_revision=cfg, execution_mode="planning", planning_scope="fixture",
                  goal="private-goal", status="QUEUED", stage="S2", version=9, last_event_seq=9)
        db.add(run)
        db.flush()
        for seq, (seconds, kind, state) in enumerate([
            (-10, "run.state_changed", "QUEUED"), (0, "run.state_changed", "RUNNING"),
            (1, "run.state_changed", "WAITING_USER"), (180, "run.state_changed", "QUEUED"),
            (180, "decision.resolved", "QUEUED"), (182, "run.state_changed", "RUNNING"),
            (183, "run.state_changed", "PAUSING"), (184, "run.state_changed", "PAUSED"),
            (300, "run.state_changed", "QUEUED"),
        ], 1):
            db.add(RunEvent(run_id=run.id, seq=seq, run_version=seq, kind=kind, payload={"status": state},
                            created_at=begin + timedelta(seconds=seconds)))
        # No preceding enqueue evidence for this historical claim.
        old = Run(**identity, config_revision=cfg, execution_mode="planning", planning_scope="fixture",
                  goal="private-old", status="FAILED", stage="S1", version=2, last_event_seq=1)
        db.add(old)
        db.flush()
        db.add(RunEvent(run_id=old.id, seq=1, run_version=2, kind="run.state_changed",
                        payload={"status": "RUNNING"}, created_at=begin))
    metrics.main(args)
    output = capsys.readouterr().out
    assert "private-goal" not in output and conv not in output
    queues = json.loads(output)["queues"]
    assert queues["claim_window"] == {"since": begin.isoformat(), "until": end.isoformat()}
    ask, plan = (queues["by_queue"][kind] for kind in ("ask", "plan"))
    expected_age = (datetime.fromisoformat(queues["backlog_as_of"]) - end).total_seconds() * 1000
    for lane in (ask, plan):
        assert lane["queued"] == 1 and lane["unknown_age"] == 0
        assert lane["oldest_known_age_ms"] == pytest.approx(expected_age, abs=0.01, rel=0)
    assert ask["claim_wait_ms"] == {"observed": 1, "unknown": 0, "p95": 3000}
    assert plan["claim_wait_ms"] == {"observed": 2, "unknown": 1, "p95": 9600}
