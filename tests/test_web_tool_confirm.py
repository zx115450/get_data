"""HTTP integration for POST …/tools/confirm (idempotency, confirm, version)."""
from __future__ import annotations

from uuid import UUID

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import update

from server.web.app import create_app
from server.web.generation_records import GenerationJob
from server.web.models import ProblemRevision, Run
from server.web.security import content_digest
from test_web_artifacts import _accepted_plan
from test_web_postgres import MATERIALS, ORIGIN, PREFIX, _login, _workspace, _write, web_db
from test_web_tenant_provenance import _add_tenant_and_model

GENERATOR = "import sys\nprint(1 + int(sys.argv[sys.argv.index('--index') + 1]))\n"
VALIDATOR = "raise SystemExit(0 if 1 <= int(input()) <= 100 else 1)\n"


def _confirm(client, csrf, conversation_id, body, *, key=None):
    return _write(client, csrf, f"/conversations/{conversation_id}/tools/confirm", body, key=key)


def test_confirm_patch_materials_idempotent_and_version_conflict(web_db):
    settings, _sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        problem, conversation = _workspace(client, actor)
        csrf = actor["csrf_token"]
        body = {
            "name": "patch_materials",
            "args": {"fields": {"statement": "新题面内容。"}},
            "input_revision": 1,
            "confirmed": True,
        }
        first = _confirm(client, csrf, conversation, body, key="patch-1")
        assert first.status_code == 200, first.text
        assert first.json()["ok"] is True
        assert first.json()["data"]["revision"] == 2
        assert first.json()["data"]["fields"] == ["statement"]
        assert _confirm(client, csrf, conversation, body, key="patch-1").json() == first.json()

        stale = _confirm(client, csrf, conversation, body, key="patch-stale")
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "VERSION_CONFLICT"

        problem_row = client.get(PREFIX + f"/problems/{problem}").json()
        assert problem_row["current_revision"] == 2


def test_confirm_requires_flag_and_rejects_unknown_tool(web_db):
    settings, _sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conversation = _workspace(client, actor)
        csrf = actor["csrf_token"]
        denied = _confirm(client, csrf, conversation, {
            "name": "patch_materials",
            "args": {"fields": {"statement": "x"}},
            "input_revision": 1,
            "confirmed": False,
        })
        assert denied.status_code == 422
        assert denied.json()["error"]["code"] == "CONFIRM_REQUIRED"

        # Pydantic rejects names outside the Literal allow-list before handler.
        bad = _confirm(client, csrf, conversation, {
            "name": "list_conversation_packs",
            "args": {},
            "input_revision": 1,
            "confirmed": True,
        })
        assert bad.status_code == 422


def test_confirm_enqueue_plan_creates_run(web_db):
    settings, sessions = web_db
    cfg = _add_tenant_and_model(sessions)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conversation = _workspace(
            client, actor, materials={**MATERIALS, "statement": "给定整数，1 ≤ n ≤ 100。"},
        )
        csrf = actor["csrf_token"]
        body = {
            "name": "enqueue_plan",
            "args": {"goal": "15 组连通图"},
            "input_revision": 1,
            "config_revision": cfg,
            "confirmed": True,
        }
        created = _confirm(client, csrf, conversation, body, key="plan-1")
        assert created.status_code == 200, created.text
        data = created.json()["data"]
        assert data["status"]
        run_id = UUID(data["run_id"])
        assert _confirm(client, csrf, conversation, body, key="plan-1").json() == created.json()
        snap = client.get(PREFIX + f"/runs/{run_id}/workflow").json()
        assert snap["run"]["id"] == str(run_id)
        assert snap["run"]["conversation_id"] == conversation


def test_confirm_enqueue_generation_stage(web_db):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, run_id = _accepted_plan(client, sessions)
        csrf = actor["csrf_token"]
        conversation = client.get(PREFIX + f"/runs/{run_id}/workflow").json()["run"]["conversation_id"]
        with sessions.begin() as db:
            run = db.get(Run, run_id)
            revision = db.get(ProblemRevision, (run.problem_id, run.input_revision))
            materials = {
                **revision.materials,
                "generator_source": GENERATOR,
                "validator_source": VALIDATOR,
            }
            db.execute(update(ProblemRevision).where(
                ProblemRevision.problem_id == revision.problem_id,
                ProblemRevision.number == revision.number,
            ).values(materials=materials, digest=content_digest(materials)))

        body = {
            "name": "enqueue_generation_stage",
            "args": {"entry": "pack"},
            "input_revision": 1,
            "run_id": str(run_id),
            "plan_revision": 1,
            "confirmed": True,
        }
        created = _confirm(client, csrf, conversation, body, key="gen-stage-1")
        assert created.status_code == 200, created.text
        data = created.json()["data"]
        assert data["status"] == "queued" and data["entry"] == "pack" and data["reused"] is False
        job_id = data["job_id"]
        assert _confirm(client, csrf, conversation, body, key="gen-stage-1").json() == created.json()
        # Same logical request without idempotency key reuses the active job.
        again = _confirm(client, csrf, conversation, body, key="gen-stage-2")
        assert again.status_code == 200
        assert again.json()["data"]["job_id"] == job_id
        assert again.json()["data"]["reused"] is True
        with sessions.begin() as db:
            job = db.get(GenerationJob, UUID(job_id))
            assert job is not None and job.status == "queued"


def test_confirm_suggest_from_purpose_helper(web_db):
    settings, _sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        csrf = actor["csrf_token"]
        ok = client.post(
            PREFIX + "/tools/suggest-from-purpose",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"purpose": "start", "options": [{"label": "开始", "value": "15 组"}]},
        )
        assert ok.status_code == 200
        assert ok.json()["name"] == "enqueue_plan"
        missing = client.post(
            PREFIX + "/tools/suggest-from-purpose",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"purpose": "clarify", "options": [{"label": "a", "value": "a"}]},
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "NO_SUGGESTION"
