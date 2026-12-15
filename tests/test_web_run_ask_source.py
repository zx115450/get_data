from __future__ import annotations

import json
from uuid import UUID

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from server.web.app import create_app
from server.web.ask_worker import AskWorker
from server.web.models import AskTurn, IdempotencyRecord, Message, Run, RunAskSource
from server.web.security import content_digest
from server.web.workflow.planning import ModelReply
from server.web.workflow.scheduler import PlanningScheduler
from test_web_planning import ANSWERS, DRAFT
from test_web_postgres import MATERIALS, ORIGIN, PREFIX, _decide, _gate, _login, _snapshot, _workspace, _write, web_db
from test_web_tenant_provenance import _add_tenant_and_model, _start_ask


def _plan_body(client, cfg, revision=1):
    return {"input_revision": revision, "config_revision": cfg, "goal": "用户编辑后的覆盖目标",
            "scope_version": client.get(PREFIX + "/planning-config").json()["scope_version"],
            "acknowledge_external_model": True}


def test_adopted_ask_stays_a_separate_trace_through_approval_and_idempotent_retry(web_db):
    settings, sessions = web_db
    cfg = _add_tenant_and_model(sessions)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conv = _workspace(client, actor, materials={**MATERIALS, "statement": "给定整数，1 ≤ n ≤ 100。"})
        base = f"/conversations/{conv}"
        turn = _start_ask(client, actor, conv, cfg, question="PRIVATE_ASK_QUESTION")
        assert AskWorker(sessions, lambda req: iter(["PRIVATE_ASK_REPLY"])).tick()
        src = client.get(PREFIX + base + "/ask/latest").json()["assistant_seq"]
        csrf = actor["csrf_token"]
        body = {**_plan_body(client, cfg), "source_ask_seq": src}
        path = base + "/planning-runs"
        first = _write(client, csrf, path, body, key="adopt")
        assert first.status_code == 201, first.text
        run = UUID(first.json()["id"])
        assert _write(client, csrf, path, body, key="adopt").json() == first.json()
        changed = _write(client, csrf, path, {**body, "source_ask_seq": None}, key="adopt")
        assert changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        trace = client.get(f"{PREFIX}/runs/{run}/trace").json()
        attrs = trace["spans"][0]["attributes"]
        origin = client.get(f"{PREFIX}{base}/messages/{src}/trace").json()
        assert trace["trace_id"] == run.hex != origin["trace_id"]
        assert trace["spans"][0]["parent_span_id"] is None
        assert attrs["source_ask_seq"] == src and attrs["source_ask_trace_id"] == origin["trace_id"] == UUID(turn).hex
        sent = []

        def transport(policy, system, user):
            sent.append(json.loads(user))
            return ModelReply(json.dumps(DRAFT), 6, 2)

        worker = PlanningScheduler(sessions, transport)
        assert worker.tick()
        state = _snapshot(client, run)
        assert _decide(client, actor, run, state, _gate(state), {"action": "answer", "answers": ANSWERS}).is_success
        assert worker.tick() and not sent
        state = _snapshot(client, run)
        assert _decide(client, actor, run, state, _gate(state), {"action": "approve"}).is_success
        assert worker.tick() and len(sent) == 1 and sent[0]["goal"] == body["goal"]
        assert "PRIVATE_ASK" not in str(sent)
        state = _snapshot(client, run)
        assert _decide(client, actor, run, state, _gate(state), {"action": "approve"}).is_success
        final = client.get(f"{PREFIX}/runs/{run}/trace").json()
        assert final["status"] == "PLAN_READY" and final["spans"][0]["attributes"]["source_ask_seq"] == src
        with sessions() as db:
            assert db.scalar(select(func.count()).select_from(RunAskSource)) == 1
            assert db.get(RunAskSource, run).turn_id == UUID(turn)
        for mutation in [update(RunAskSource).values(turn_id=UUID(turn)), delete(RunAskSource)]:
            with pytest.raises(IntegrityError), sessions.begin() as db:
                db.execute(mutation.where(RunAskSource.run_id == run))


def test_plan_rejects_invalid_ask_origins_and_keeps_legacy_request_digest(web_db):
    settings, sessions = web_db
    cfg = _add_tenant_and_model(sessions)
    with (TestClient(create_app(settings), base_url=ORIGIN) as alice,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, _ = _login(alice)
        outsider, _ = _login(other, "remoteadmin")
        problem, convo = _workspace(alice, actor)
        _, foreign_convo = _workspace(other, outsider)
        csrf = actor["csrf_token"]
        base = f"/conversations/{convo}"
        turn = _start_ask(alice, actor, convo, cfg)
        path = base + "/planning-runs"
        body = _plan_body(alice, cfg)
        def rejects(client, token, target, seq, code="ASK_SOURCE_NOT_FOUND", data=None):
            resp = _write(client, token, target, {**(data or body), "source_ask_seq": seq})
            assert resp.status_code == (409 if code == "ASK_SOURCE_REVISION_CHANGED" else 404)
            assert resp.json()["error"]["code"] == code

        rejects(alice, csrf, path, 2)  # turn is queued; no assistant response exists
        assert AskWorker(sessions, lambda _: iter(["完成"])).tick()
        info = alice.get(PREFIX + base + "/ask/latest").json()
        seq = info["assistant_seq"]
        rejects(alice, csrf, path, info["user_seq"])
        foreign = _write(other, outsider["csrf_token"], path, {**body, "source_ask_seq": seq})
        assert foreign.status_code == 404
        rejects(other, outsider["csrf_token"], f"/conversations/{foreign_convo}/planning-runs", seq)
        second = _write(alice, csrf, "/conversations", {"title": "同一题目的其他会话", "problem_id": problem}).json()["id"]
        rejects(alice, csrf, f"/conversations/{second}/planning-runs", seq)
        with sessions.begin() as db:
            db.get(AskTurn, UUID(turn)).status = "failed"
        rejects(alice, csrf, path, seq)  # legacy or inconsistent row with an assistant_seq but no completed turn
        with sessions.begin() as db:
            db.get(AskTurn, UUID(turn)).status = "completed"
            db.get(Message, (UUID(convo), seq)).role = "user"
        rejects(alice, csrf, path, seq)
        with sessions.begin() as db:
            db.get(Message, (UUID(convo), seq)).role = "assistant"
        assert _write(alice, csrf, f"/problems/{problem}/revisions", {
            "expected_version": 1, "materials": {**MATERIALS, "statement": "第二版题意。"}}).status_code == 201
        current = _plan_body(alice, cfg, revision=2)
        rejects(alice, csrf, path, seq, "ASK_SOURCE_REVISION_CHANGED", current)
        with sessions() as db:
            assert db.scalar(select(func.count()).select_from(Run)) == 0
        legacy = _write(alice, csrf, path, current, key="legacy")
        assert legacy.status_code == 201
        assert _write(alice, csrf, path, {**current, "source_ask_seq": None}, key="legacy").json() == legacy.json()
        attrs = alice.get(f"{PREFIX}/runs/{legacy.json()['id']}/trace").json()["spans"][0]["attributes"]
        assert "source_ask_seq" not in attrs and "source_ask_trace_id" not in attrs
        with sessions() as db:
            receipt = db.get(IdempotencyRecord, (UUID(actor["id"]), "create_planning", "legacy"))
            assert receipt.digest == content_digest({"path": PREFIX + path, "body": current})
        with pytest.raises(IntegrityError), sessions.begin() as db:
            db.add(RunAskSource(run_id=UUID(legacy.json()["id"]), turn_id=UUID(turn)))  # old-revision source
