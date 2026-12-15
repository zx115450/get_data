from __future__ import annotations

import json
import re
import subprocess
import sys
from uuid import UUID

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from server.web.app import create_app
from server.web.ask_worker import AskWorker
from server.web.models import AskTurn, StageAttempt
from server.web.workflow.planning import ModelReply
from server.web.workflow.scheduler import PlanningScheduler
from test_web_planning import ANSWERS, DRAFT
from test_web_postgres import MATERIALS, ORIGIN, PREFIX, _decide, _gate, _login, _snapshot, _workspace, _write, web_db
from test_web_tenant_provenance import _add_tenant_and_model, _start_ask
from utils.run_trace import run_traceparent


def _spans(trace, name):
    return [s for s in trace["spans"] if s["name"] == name]


def _tree(trace):
    spans = trace["spans"]
    ids = {s["span_id"] for s in spans}
    assert re.fullmatch(r"[0-9a-f]{32}", trace["trace_id"]) and len(ids) == len(spans)
    assert all(re.fullmatch(r"[0-9a-f]{16}", item) for item in ids)
    assert spans[0]["parent_span_id"] is None
    assert all(s["parent_span_id"] in ids for s in spans[1:])
    assert all("PRIVATE" not in json.dumps(s) for s in spans)


def test_ask_idempotent_submission_worker_process_and_provider_use_one_trace(web_db):
    settings, sessions = web_db
    cfg = _add_tenant_and_model(sessions)
    with (TestClient(create_app(settings), base_url=ORIGIN) as user,
          TestClient(create_app(settings), base_url=ORIGIN) as foreign):
        actor, _ = _login(user)
        _, conv = _workspace(user, actor)
        path = f"/conversations/{conv}/ask"
        body = {"config_revision": cfg, "input_revision": 1, "text": "PRIVATE_QUESTION", "acknowledge_external_model": True}
        created = _write(user, actor["csrf_token"], path, body, key="same")
        assert created.status_code == 201
        rid = created.headers["x-request-id"]
        turn_id = created.json()["id"]
        replay = _write(user, actor["csrf_token"], path, body, key="same")
        assert replay.json() == created.json() and replay.headers["x-request-id"] != rid
        url = f"{PREFIX}{path}/{turn_id}/trace"
        assert foreign.get(url).status_code == 401
        _login(foreign, "admin")
        assert foreign.get(url).status_code == 404
        waiting = user.get(url).json()
        assert waiting["request_id"] == rid and waiting["trace_id"] == UUID(turn_id).hex
        assert waiting["status"] == "queued" and not _spans(waiting, "model.call")
        # The independent worker opens a new pool against the same migrated schema and uses the real SDK.
        script = """
import json, os, httpx
from server.web import provider_client
from server.web.config import DatabaseSettings
from server.web.database import connect
from server.web.ask_worker import AskWorker
os.environ["GET_DATA_WEB_PLANNING_API_KEY"] = "PRIVATE_FIXTURE_TOKEN"
provider_client.public_address = lambda *_: "93.184.216.34"
outbound = []
def reply(transport, request):
    outbound.append(request.headers["traceparent"])
    assert request.url.path == "/v1/responses"
    events = [{"type":"response.output_text.delta","delta":"PRIVATE_REPLY"},
              {"type":"response.completed","response":{"status":"completed","usage":{"input_tokens":6,"output_tokens":2,"total_tokens":8}}}]
    return httpx.Response(200, headers={"content-type":"text/event-stream"},
                          content="".join("data: " + json.dumps(e) + "\\n\\n" for e in events).encode())
httpx.HTTPTransport.handle_request = reply
settings = DatabaseSettings()
engine, sessions = connect(settings)
try:
    worker = AskWorker(sessions, settings=settings)
    assert worker.tick() and not worker.tick()
    print(json.dumps(outbound))
finally:
    engine.dispose()
"""
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, check=True, text=True)
        done = user.get(url).json()
        _tree(done)
        assert done["request_id"] == rid and done["status"] == "completed"
        assert [s["span_id"] for s in done["spans"][:2]] == [s["span_id"] for s in waiting["spans"]]
        model, = _spans(done, "model.call")
        work, = _spans(done, "ask.worker")
        assert model["parent_span_id"] == work["span_id"] and model["attributes"]["total_tokens"] == 8
        assert model["started_at"] >= work["started_at"] and model["ended_at"] == work["ended_at"]
        assert json.loads(result.stdout) == [f"00-{done['trace_id']}-{model['span_id']}-01"]
        seq = user.get(PREFIX + path + "/latest").json()["assistant_seq"]
        message_url = f"{PREFIX}/conversations/{conv}/messages/{seq}/trace"
        assert user.get(message_url).json() == done and foreign.get(message_url).status_code == 404
        assert user.get(message_url.replace(f"/{seq}/", f"/{seq-1}/")).status_code == 404


def test_ask_failure_before_dispatch_and_legacy_time_gaps(web_db):
    settings, sessions = web_db
    cfg = _add_tenant_and_model(sessions)
    with TestClient(create_app(settings), base_url=ORIGIN) as user:
        actor, _ = _login(user)
        _, conv = _workspace(user, actor)
        turn = _start_ask(user, actor, conv, cfg)
        with sessions.begin() as db:
            db.get(AskTurn, UUID(turn)).authorized_input_digest = "1" * 64
        worker = AskWorker(sessions, lambda *_: pytest.fail("request was never authorized"))
        assert worker.tick()
        url = f"{PREFIX}/conversations/{conv}/ask/{turn}/trace"
        failed = user.get(url).json()
        assert failed["status"] == "failed" and not _spans(failed, "model.call")
        assert failed["spans"][0]["attributes"]["error_code"] == "ASK_CONTEXT_CHANGED"
        assert _spans(failed, "ask.worker")[0]["ended_at"]
        with sessions.begin() as db:
            old = db.get(AskTurn, UUID(turn))
            old.request_id = old.claimed_at = old.finished_at = None
            old.dispatched_at = old.created_at
            old.error_code = "PRIVATE_INTERNAL_EXCEPTION"
        historical = user.get(url).json()
        _tree(historical)
        assert historical["request_id"] is None and historical["spans"][0]["ended_at"] is None
        model, = _spans(historical, "model.call")
        assert model["status"] == "UNKNOWN" and model["started_at"] is model["ended_at"] is None


@pytest.mark.parametrize("outcome", ["accepted", "cancelled"])
def test_plan_trace_retries_approvals_model_settlement_and_artifacts(web_db, outcome):
    settings, sessions = web_db
    cfg = _add_tenant_and_model(sessions)
    calls = []

    def transport(policy, system, payload):
        calls.append(True)
        return ModelReply(json.dumps(DRAFT), 10, 2, 12)

    worker = PlanningScheduler(sessions, transport)
    with (TestClient(create_app(settings), base_url=ORIGIN) as user,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, _ = _login(user)
        _login(other, "remoteadmin")
        _, conv = _workspace(user, actor, {**MATERIALS, "statement": "PRIVATE 1 ≤ n ≤ 100。"})
        csrf = actor["csrf_token"]
        config = user.get(PREFIX + "/planning-config").json()
        created = _write(user, csrf, f"/conversations/{conv}/planning-runs", {
            "input_revision": 1, "goal": "PRIVATE_GOAL", "config_revision": cfg,
            "scope_version": config["scope_version"], "acknowledge_external_model": True})
        run = UUID(created.json()["id"])
        url = f"{PREFIX}/runs/{run}/trace"
        assert other.get(url).status_code == 404
        started = user.get(url).json()
        assert started["request_id"] == created.headers["x-request-id"]
        assert run_traceparent(run) == f"00-{started['trace_id']}-{started['spans'][0]['span_id']}-01"
        lease = worker.claim()
        with sessions.begin() as db:
            db.get(StageAttempt, (run, lease.number)).expires_at = db.scalar(select(func.now()))
        assert worker.recover_expired() == 1
        snap = _snapshot(user, run)
        resume = _write(user, csrf, f"/runs/{run}/resume", {"expected_version": snap["run"]["version"]})
        assert resume.status_code == 202 and worker.tick()
        snap = _snapshot(user, run)
        answer = _decide(user, actor, run, snap, _gate(snap), {"action": "answer", "answers": ANSWERS})
        assert answer.is_success and worker.tick()
        snap = _snapshot(user, run)
        approval = _decide(user, actor, run, snap, _gate(snap), {"action": "approve"})
        assert approval.is_success and not calls
        assert not _spans(user.get(url).json(), "model.call")
        if outcome == "accepted":
            assert worker.tick() and calls == [True]
            snap = _snapshot(user, run)
            assert _decide(user, actor, run, snap, _gate(snap), {"action": "approve"}).is_success
            download = user.get(f"{PREFIX}/runs/{run}/range.json")
            assert download.status_code == 200
        else:
            lease = worker.claim()
            before = user.get(url).json()
            assert _spans(before, "model.reservation")[0]["status"] == "RESERVED"
            assert not _spans(before, "model.call") and worker._begin_send(lease)
            snap = _snapshot(user, run)
            assert _write(user, csrf, f"/runs/{run}/cancel", {"expected_version": snap["run"]["version"]}).is_success
            with sessions.begin() as db:
                db.get(StageAttempt, (run, lease.number)).expires_at = db.scalar(select(func.clock_timestamp()))
            assert worker.recover_expired() == 1
        final = user.get(url).json()
        _tree(final)
        assert final["request_id"] == started["request_id"] and final["spans"][0]["ended_at"]
        assert {span["attributes"]["attempt"] for span in _spans(final, "stage.attempt")} == {1, 2, 3, 4}
        assert _spans(final, "stage.attempt")[0]["status"] == "INTERRUPTED"
        assert resume.headers["x-request-id"] in {s["attributes"].get("request_id") for s in _spans(final, "run.transition")}
        assert _spans(final, "user.questions")[0]["attributes"]["request_id"] == answer.headers["x-request-id"]
        model, = _spans(final, "model.call")
        assert model["parent_span_id"] == _spans(final, "stage.attempt")[-1]["span_id"] and model["started_at"]
        if outcome == "accepted":
            assert final["status"] == "PLAN_READY" and model["status"] == "RETURNED"
            assert model["attributes"]["total_tokens"] == 12
            artifact, = _spans(final, "artifact.archive")
            assert artifact["attributes"]["kind"] == "range.json" and artifact["attributes"]["size_bytes"] > 0
            assert artifact["attributes"]["request_id"] == download.headers["x-request-id"]
            assert artifact["started_at"] and artifact["ended_at"] >= artifact["started_at"]
        else:
            assert final["status"] == "CANCELLED" and model["status"] == "UNKNOWN" and model["ended_at"] is None
            assert not _spans(final, "artifact.archive")
