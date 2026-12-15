"""Server-side sandbox generation: enqueue, poll, download data.zip."""
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient

from server.web.app import create_app
from server.web import generation_worker
from server.web.config import WebSettings
from server.web.generation_records import GenerationJob
from sqlalchemy import select
from test_web_artifacts import _accepted_plan
from test_web_postgres import ORIGIN, PREFIX, _login, _write, web_db

GENERATOR = "import sys\nprint(1 + int(sys.argv[sys.argv.index('--index') + 1]))\n"
VALIDATOR = "raise SystemExit(0 if 1 <= int(input()) <= 100 else 1)\n"


def test_generation_job_poll_and_download(web_db, tmp_path):
    from server.web.models import ProblemRevision, Run
    from sqlalchemy import update

    base_settings, sessions = web_db
    settings = WebSettings(
        database_url=base_settings.database_url,
        origin=ORIGIN,
        generation_dir=tmp_path / "generation",
    )
    with TestClient(create_app(settings), base_url=ORIGIN) as client, \
            TestClient(create_app(settings), base_url=ORIGIN) as other:
        actor, base, run_id = _accepted_plan(client, sessions)
        admin, _ = _login(other, "admin")
        endpoint = base + "/generation"
        body = {"plan_revision": 1}
        assert other.get(PREFIX + endpoint).status_code == 404
        assert _write(other, admin["csrf_token"], endpoint, body).status_code == 404
        assert _write(client, actor["csrf_token"], endpoint, {"plan_revision": 2}).status_code == 409
        assert client.post(PREFIX + endpoint, json=body).status_code == 403

        catalog = client.get(PREFIX + endpoint).json()
        assert catalog["job"] is None and catalog["plan_revision"] == 1
        assert catalog["programs_revision"] is None
        assert catalog["input_revision"] >= 1
        assert catalog["generator_ready"] is False and catalog["validator_ready"] is False
        assert "gen.py" in catalog["missing_programs"] and "validate.py" in catalog["missing_programs"]
        assert catalog["generator_name"] == "gen.py"
        # Without a personal model, missing programs still block enqueue.
        if not catalog.get("auto_fill_available"):
            assert catalog["programs_ready"] is False
            blocked = _write(client, actor["csrf_token"], endpoint, body, key="missing")
            assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "MATERIALS_INCOMPLETE"
            assert _write(client, actor["csrf_token"], endpoint,
                          {"plan_revision": 1, "entry": "generator"}, key="stage-gen-blocked"
                          ).status_code == 409
            assert _write(client, actor["csrf_token"], endpoint,
                          {"plan_revision": 1, "entry": "pack"}, key="stage-pack-blocked"
                          ).status_code == 409

        with sessions.begin() as db:
            run = db.get(Run, run_id)
            revision = db.get(ProblemRevision, (run.problem_id, run.input_revision))
            materials = {**revision.materials, "generator_source": GENERATOR, "validator_source": VALIDATOR}
            from server.web.security import content_digest
            db.execute(update(ProblemRevision).where(
                ProblemRevision.problem_id == revision.problem_id,
                ProblemRevision.number == revision.number,
            ).values(materials=materials, digest=content_digest(materials)))

        catalog = client.get(PREFIX + endpoint).json()
        assert catalog["programs_ready"] is True
        assert catalog["generator_ready"] is True and catalog["validator_ready"] is True
        assert catalog["programs_revision"] == catalog["input_revision"]

        created = _write(client, actor["csrf_token"], endpoint, body, key="gen-1")
        assert created.status_code == 202, created.text
        job = created.json()
        assert job["status"] == "queued"
        assert job["generator_suffix"] == ".py"
        assert _write(client, actor["csrf_token"], endpoint, body, key="gen-1").json() == job
        assert _write(client, actor["csrf_token"], endpoint, body, key="gen-2").json()["id"] == job["id"]
        assert other.get(PREFIX + endpoint + "/" + job["id"]).status_code == 404

        assert generation_worker.tick(sessions, settings)
        status = client.get(PREFIX + endpoint + "/" + job["id"]).json()
        assert status["status"] == "succeeded"
        assert status["data_size_bytes"] > 0
        assert status["report"]["count"] == 15
        assert status["download_path"].endswith(f"/generation/{job['id']}/data.zip")

        download = client.get(status["download_path"])
        assert download.status_code == 200
        assert download.headers["content-type"] == "application/zip"
        assert sha256(download.content).hexdigest() == status["data_sha256"]
        with ZipFile(BytesIO(download.content)) as archive:
            assert len(archive.namelist()) == 30
        assert other.get(status["download_path"]).status_code == 404

        latest_catalog = client.get(PREFIX + endpoint).json()
        latest = latest_catalog["job"]
        assert latest["id"] == job["id"] and latest["status"] == "succeeded"
        assert len(latest_catalog["packs"]) == 1
        pack = latest_catalog["packs"][0]
        assert pack["id"] == job["id"] and pack["version"] == 1
        assert pack["download_path"] == status["download_path"]
        assert pack["data_sha256"] == status["data_sha256"]
        with sessions() as db:
            rows = db.scalars(select(GenerationJob).where(GenerationJob.run_id == run_id)).all()
            assert len(rows) == 1 and rows[0].status == "succeeded"

        # A second pack keeps both versions for the conversation.
        again = _write(client, actor["csrf_token"], endpoint, body, key="gen-again")
        assert again.status_code == 202 and again.json()["id"] != job["id"]
        assert generation_worker.tick(sessions, settings)
        history = client.get(PREFIX + endpoint).json()["packs"]
        assert [item["version"] for item in history] == [2, 1]
        assert {item["id"] for item in history} == {job["id"], again.json()["id"]}
        second = client.get(history[0]["download_path"])
        assert second.status_code == 200 and sha256(second.content).hexdigest() == history[0]["data_sha256"]


def test_pack_entry_uses_existing_programs_without_auto_fill(web_db, tmp_path):
    from server.web.models import ProblemRevision, Run
    from sqlalchemy import update

    base_settings, sessions = web_db
    settings = WebSettings(
        database_url=base_settings.database_url,
        origin=ORIGIN,
        generation_dir=tmp_path / "generation-pack",
    )
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, run_id = _accepted_plan(client, sessions)
        endpoint = base + "/generation"
        with sessions.begin() as db:
            run = db.get(Run, run_id)
            revision = db.get(ProblemRevision, (run.problem_id, run.input_revision))
            materials = {**revision.materials, "generator_source": GENERATOR, "validator_source": VALIDATOR}
            from server.web.security import content_digest
            db.execute(update(ProblemRevision).where(
                ProblemRevision.problem_id == revision.problem_id,
                ProblemRevision.number == revision.number,
            ).values(materials=materials, digest=content_digest(materials)))
        created = _write(client, actor["csrf_token"], endpoint,
                         {"plan_revision": 1, "entry": "pack"}, key="pack-only")
        assert created.status_code == 202, created.text
        assert created.json()["report"]["entry"] == "pack"
        assert generation_worker.tick(sessions, settings)
        status = client.get(PREFIX + endpoint + "/" + created.json()["id"]).json()
        assert status["status"] == "succeeded"
        assert status["data_size_bytes"] > 0
        assert status["report"]["entry"] == "pack"


def test_generation_uses_latest_programs_without_replan(web_db, tmp_path):
    from server.web.models import Problem, ProblemRevision, Run
    from server.web.security import content_digest
    from sqlalchemy import update

    base_settings, sessions = web_db
    settings = WebSettings(
        database_url=base_settings.database_url,
        origin=ORIGIN,
        generation_dir=tmp_path / "generation-latest",
    )
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, run_id = _accepted_plan(client, sessions)
        endpoint = base + "/generation"
        body = {"plan_revision": 1}
        assert client.get(PREFIX + endpoint).json()["programs_ready"] is False

        with sessions.begin() as db:
            run = db.get(Run, run_id)
            bound = db.get(ProblemRevision, (run.problem_id, run.input_revision))
            materials = {**bound.materials, "generator_source": GENERATOR, "validator_source": VALIDATOR}
            newer = ProblemRevision(
                problem_id=run.problem_id, number=run.input_revision + 1,
                materials=materials, digest=content_digest(materials),
            )
            db.add(newer)
            db.execute(update(Problem).where(Problem.id == run.problem_id).values(
                current_revision=run.input_revision + 1))

        catalog = client.get(PREFIX + endpoint).json()
        assert catalog["programs_ready"] is True
        assert catalog["programs_revision"] == catalog["input_revision"] + 1
        assert catalog["latest_programs_ready"] is True
        created = _write(client, actor["csrf_token"], endpoint, body, key="gen-latest")
        assert created.status_code == 202, created.text
        assert generation_worker.tick(sessions, settings)
        status = client.get(PREFIX + endpoint + "/" + created.json()["id"]).json()
        assert status["status"] == "succeeded"


def test_only_generator_or_validator_failures_ask_for_a_tune():
    assert generation_worker.needs_user_tune("第 1 组（random/random）生成器 退出码 1")
    assert generation_worker.needs_user_tune("validator编译失败（1）")
    assert not generation_worker.needs_user_tune("标程编译失败（1）")
    assert not generation_worker.needs_user_tune("第 1 组生成器 无法启动受限进程")


def test_generator_failure_waits_for_the_user_before_tuning(web_db, tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from server.web.models import ProblemRevision, Run
    from sqlalchemy import update

    base_settings, sessions = web_db
    settings = WebSettings(
        database_url=base_settings.database_url,
        origin=ORIGIN,
        generation_dir=tmp_path / "generation-tune",
    )
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, run_id = _accepted_plan(client, sessions)
        endpoint = base + "/generation"
        body = {"plan_revision": 1}
        with sessions.begin() as db:
            run = db.get(Run, run_id)
            revision = db.get(ProblemRevision, (run.problem_id, run.input_revision))
            materials = {**revision.materials, "generator_source": GENERATOR, "validator_source": VALIDATOR}
            from server.web.security import content_digest
            db.execute(update(ProblemRevision).where(
                ProblemRevision.problem_id == revision.problem_id,
                ProblemRevision.number == revision.number,
            ).values(materials=materials, digest=content_digest(materials)))
        created = _write(client, actor["csrf_token"], endpoint, body, key="tune-job")
        assert created.status_code == 202, created.text
        job_id = created.json()["id"]
        with sessions.begin() as db:
            job = db.get(GenerationJob, job_id)
            job.status = "failed"
            job.error_code = "PROGRAM_NEEDS_TUNE"
            job.error_message = "第 1 组（random/random）生成器 退出码 1"
            job.finished_at = datetime.now(timezone.utc)
        refused = _write(client, actor["csrf_token"], endpoint + "/" + job_id + "/tune",
                         {"target": "checker"}, key="tune-bad")
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "GENERATION_NOT_TUNABLE"
        queued = _write(client, actor["csrf_token"], endpoint + "/" + job_id + "/tune",
                        {"target": "generator"}, key="tune-ok")
        assert queued.status_code == 202, queued.text
        assert queued.json()["status"] == "queued"
        assert queued.json()["report"]["tune"] == "generator"
        with sessions.begin() as db:
            assert db.get(GenerationJob, job_id).published_at is None

        def approved(**kwargs):
            assert kwargs["target"] == "generator"
            assert "退出码" in kwargs["failure"]
            return kwargs["generator"], kwargs["validator"]

        monkeypatch.setattr(generation_worker, "tune_program", approved)
        assert generation_worker.tick(sessions, settings)
        status = client.get(PREFIX + endpoint + "/" + job_id).json()
        assert status["status"] == "succeeded"
