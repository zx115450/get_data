"""Approved exports through the API, the worker, the archive and its owner boundary."""
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import UUID

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from server.web import archive_worker, artifacts
from server.web.app import create_app
from server.web.artifact_records import ArchiveJob, RunArtifact
from server.web.config import WebSettings
from server.web.models import ModelConfigRevision, User
from server.web.workflow.planning import ModelReply
from server.web.workflow.scheduler import PlanningScheduler
from storage.artifact_objects import ArtifactIntegrityError, ArtifactStoreError
from test_web_planning import ANSWERS, DRAFT
from test_web_postgres import MATERIALS, ORIGIN, PREFIX, _decide, _gate, _login, _snapshot, _workspace, _write, web_db


class ArchiveBroker:
    """Test the Pika channel contract without opening a broker connection."""
    def __init__(self):
        self.messages, self.acked, self.dead = [], [], []
        self.confirmed = False
        self.interrupt_publish = False

    def channel(self):
        return self

    def close(self):
        pass

    def queue_declare(self, *, queue, durable, arguments=None):
        assert durable and queue in (archive_worker.QUEUE, archive_worker.DEAD_QUEUE)
        if queue == archive_worker.QUEUE:
            assert arguments["x-dead-letter-routing-key"] == archive_worker.DEAD_QUEUE

    def confirm_delivery(self):
        self.confirmed = True

    def basic_publish(self, *, exchange, routing_key, mandatory, body, properties):
        assert self.confirmed and mandatory and properties.delivery_mode == 2
        assert exchange == "" and routing_key == archive_worker.QUEUE
        assert set(json.loads(body)) == {"job_id", "attempt"}
        self.messages.append(body)
        if self.interrupt_publish:
            raise ConnectionError("confirm lost")

    def basic_qos(self, prefetch_count):
        assert prefetch_count == 1

    def consume(self, queue, *, auto_ack, inactivity_timeout):
        assert not auto_ack and queue == archive_worker.QUEUE
        if self.messages:
            yield SimpleNamespace(delivery_tag=1), None, self.messages.pop(0)
        else:
            yield None, None, None

    def basic_ack(self, tag):
        self.acked.append(tag)

    def basic_reject(self, tag, requeue):
        assert not requeue
        self.dead.append(tag)

    def process_data_events(self, time_limit):
        from time import sleep
        sleep(0.001)


@pytest.fixture
def broker(monkeypatch):
    instance = ArchiveBroker()
    from server.web import task_dispatch
    monkeypatch.setattr(task_dispatch.pika, "BlockingConnection", lambda _: instance)
    monkeypatch.setenv("GET_DATA_WEB_RABBITMQ_URL", "amqp://unused/test")
    return instance


def _accepted_plan(client, sessions):
    actor, _ = _login(client)
    materials = {**MATERIALS, "statement": "给定整数 n，1 ≤ n ≤ 100。"}
    _, conversation = _workspace(client, actor, materials)
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="archive-test", max_calls=1, max_output_tokens=2048))
    config = client.get(PREFIX + "/planning-config").json()
    created = _write(client, actor["csrf_token"], f"/conversations/{conversation}/planning-runs", {
        "input_revision": 1, "config_revision": config["id"], "scope_version": config["scope_version"],
        "goal": "检查归档", "acknowledge_external_model": True,
    })
    assert created.status_code == 201, created.text
    run = created.json()["id"]
    worker = PlanningScheduler(sessions, lambda *args: ModelReply(json.dumps(DRAFT), 150, 76))
    for answer in ({"action": "answer", "answers": ANSWERS}, {"action": "approve"}, {"action": "approve"}):
        assert worker.tick()
        snapshot = _snapshot(client, run)
        assert client.get(f"{PREFIX}/runs/{run}/artifacts").status_code == 404
        decision = _decide(client, actor, run, snapshot, _gate(snapshot), answer)
        assert decision.status_code == 200, decision.text
    return actor, f"/runs/{run}", UUID(run)


def test_file_catalog_concurrent_first_download_and_archive(web_db, monkeypatch, broker):
    settings, sessions = web_db
    # An isolated test bucket can opt into the same assertions against a live service.
    if os.environ.get("GET_DATA_WEB_TEST_MINIO_ENDPOINT"):
        for field in ("ENDPOINT", "BUCKET", "ACCESS_KEY", "SECRET_KEY", "SECURE"):
            value = os.environ.get("GET_DATA_WEB_TEST_MINIO_" + field)
            if value is not None:
                monkeypatch.setenv("GET_DATA_WEB_MINIO_" + field, value)
        settings = WebSettings(database_url=settings.database_url, origin=ORIGIN)
    backend = "minio" if settings.minio_endpoint else "postgres"
    with (TestClient(create_app(settings), base_url=ORIGIN) as client,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, base, run_id = _accepted_plan(client, sessions)
        admin, _ = _login(other, "admin")
        catalog = base + "/artifacts"
        archive = catalog + "/archive"
        body = {"plan_revision": 1}
        assert other.get(PREFIX + catalog).status_code == 404
        assert _write(other, admin["csrf_token"], archive, body).status_code == 404
        assert _write(client, actor["csrf_token"], archive, {"plan_revision": 2}).status_code == 409
        assert client.post(PREFIX + archive, json=body).status_code == 403
        items = client.get(PREFIX + catalog).json()["items"]
        assert all(i["backend"] == "on_demand" and i["created_at"] is None for i in items)
        assert [i["kind"] for i in items] == ["range.json", "generation-kit.zip"]
        with sessions() as db:
            assert db.scalars(select(RunArtifact)).all() == []
        with ThreadPoolExecutor(max_workers=3) as pool:
            first_download = pool.submit(client.get, items[0]["download_path"])
            first_archive = pool.submit(_write, client, actor["csrf_token"], archive, body, key="repeat")
            duplicate_archive = pool.submit(_write, client, actor["csrf_token"], archive, body, key="repeat")
            assert first_download.result().status_code == 200
            result = first_archive.result()
            assert result.status_code == 202, result.text
            assert duplicate_archive.result().json() == result.json()
        job = result.json()
        status = PREFIX + archive + "/" + job["id"]
        assert job["status"] == "queued" and client.get(status).json() == job
        assert other.get(status).status_code == 404
        assert _write(client, actor["csrf_token"], archive, body, key="another").json() == job
        assert client.get(PREFIX + catalog).json()["archive_job"] == job
        broker.interrupt_publish = True
        with pytest.raises(SystemExit):
            archive_worker.main(["publish", "--once"])
        broker.interrupt_publish = False
        archive_worker.main(["publish", "--once"])
        assert len(broker.messages) == 2  # The original dispatch may have reached the broker.
        for _ in range(2):
            archive_worker.main(["consume", "--once"])
        assert len(broker.acked) == 2 and not broker.dead
        assert client.get(status).json()["status"] == "succeeded"

        # Future exporter changes must not alter bytes of this already archived revision.
        monkeypatch.setattr(artifacts, "_build", lambda *a: pytest.fail("unexpected regeneration"))
        if backend == "postgres":
            monkeypatch.setattr(artifacts, "object_store", lambda _: pytest.fail("unexpected object-store access"))
        result = client.get(PREFIX + catalog)
        assert result.json()["archive_job"] == client.get(status).json()
        assert "standard_source" not in result.text and "artifacts/v1" not in result.text
        for original, stored in zip(items, result.json()["items"], strict=True):
            assert stored["backend"] == backend and stored["created_at"]
            path = stored["download_path"]
            assert other.get(path).status_code == 404
            downloaded = client.get(path)
            assert downloaded.status_code == 200 and downloaded.headers["content-type"] == stored["media_type"]
            assert hashlib.sha256(downloaded.content).hexdigest() == stored["sha256"] == original["sha256"]
            assert len(downloaded.content) == stored["size_bytes"] == original["size_bytes"]
            assert downloaded.headers["etag"] == f'"{stored["sha256"]}"'
            assert downloaded.headers["x-content-sha256"] == stored["sha256"]
        traced = client.get(PREFIX + base + "/trace").json()
        spans = [s for s in traced["spans"] if s["name"] == "artifact.archive"]
        assert {s["attributes"]["kind"] for s in spans} == {i["kind"] for i in items}
        assert all(s["started_at"] and s["ended_at"] >= s["started_at"] for s in spans)
        with sessions() as db:
            recs = db.scalars(select(RunArtifact).where(RunArtifact.run_id == run_id)).all()
            assert len(recs) == 2 and all((r.payload is None) == (backend == "minio") for r in recs)
            recs[0].size_bytes += 1
            with pytest.raises(IntegrityError):
                db.flush()


def test_interrupted_object_store_archive_rolls_back_and_retries_same_key(web_db, monkeypatch, broker):
    settings, sessions = web_db
    objects = {}

    class Store:
        offline = True

        def put(self, key, payload, **kwargs):
            if key.endswith("/generation-kit.zip") and self.offline:
                raise ArtifactStoreError("confidential storage detail")
            objects[key] = payload

        def get(self, key, *, size, sha256):
            data = objects[key]
            if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
                raise ArtifactIntegrityError("confidential storage detail")
            return data

    store = Store()
    monkeypatch.setattr(artifacts, "object_store", lambda _: store)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, _ = _accepted_plan(client, sessions)
        path = base + "/artifacts/archive"

        def submit():
            return _write(client, actor["csrf_token"], path, {"plan_revision": 1}, key="retry")

        accepted = submit()
        assert accepted.status_code == 202 and not objects
        job_id = accepted.json()["id"]
        status = PREFIX + path + "/" + job_id
        archive_worker.main(["publish", "--once"])
        archive_worker.main(["consume", "--once"])
        retry = client.get(status)
        assert retry.json()["status"] == "queued" and retry.json()["attempt"] == 2
        assert retry.json()["error_code"] == "ARTIFACT_UNAVAILABLE" and "confidential" not in retry.text
        assert submit().json()["id"] == job_id
        archive_worker.main(["publish", "--once"])
        assert not broker.messages  # Backoff has not elapsed.
        with sessions.begin() as db:
            assert db.scalars(select(RunArtifact)).all() == []
            db.get(ArchiveJob, UUID(job_id)).available_at = func.now()
        assert len(objects) == 1
        store.offline = False
        archive_worker.main(["publish", "--once"])
        archive_worker.main(["consume", "--once"])
        assert client.get(status).json()["status"] == "succeeded" and len(objects) == 2
        item = next(k for k in objects if k.endswith("/range.json"))
        objects[item] = objects[item][::-1]
        damaged = client.get(PREFIX + base + "/range.json")
        assert damaged.status_code == 503 and damaged.json()["error"]["code"] == "ARTIFACT_INTEGRITY_ERROR"
        assert "confidential" not in damaged.text
        recheck = _write(client, actor["csrf_token"], path, {"plan_revision": 1}, key="recheck")
        assert recheck.status_code == 202 and recheck.json()["id"] != job_id
        archive_worker.main(["publish", "--once"])
        archive_worker.main(["consume", "--once"])
        failed = client.get(PREFIX + path + "/" + recheck.json()["id"]).json()
        assert failed["status"] == "failed" and failed["error_code"] == "ARTIFACT_INTEGRITY_ERROR"
        assert len(broker.dead) == 1
        monkeypatch.setattr(artifacts, "object_store", lambda _: None)
        offline = client.get(PREFIX + base + "/generation-kit.zip")
        assert offline.status_code == 503 and offline.json()["error"]["retryable"]


def test_worker_rechecks_owner_and_bounds_transient_retries(web_db, monkeypatch, broker):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, _ = _accepted_plan(client, sessions)
        path = base + "/artifacts/archive"

        def enqueue():
            with monkeypatch.context() as scoped:
                scoped.setattr(artifacts, "_build", lambda *args: pytest.fail("built files in submit request"))
                submitted = _write(client, actor["csrf_token"], path, {"plan_revision": 1})
            assert submitted.status_code == 202
            return UUID(submitted.json()["id"])

        job_id = enqueue()
        owner = UUID(actor["id"])
        with sessions.begin() as db:
            db.get(User, owner).enabled = False
        archive_worker.main(["publish", "--once"])
        archive_worker.main(["consume", "--once"])
        with sessions.begin() as db:
            assert db.get(ArchiveJob, job_id).error_code == "OWNER_DISABLED"
            assert db.scalars(select(RunArtifact)).all() == []
            db.get(User, owner).enabled = True

        job_id = enqueue()
        attempts = []

        def unavailable(db, job, _settings):
            with sessions() as observer:
                current = observer.get(ArchiveJob, job_id)
                assert current.status == "running"
                attempts.append(current.attempt)
            raise archive_worker.WebError(503, "ARTIFACT_UNAVAILABLE", "unavailable", retryable=True)

        monkeypatch.setattr(archive_worker, "store_approved_files", unavailable)
        for _ in range(3):
            with sessions.begin() as db:
                db.get(ArchiveJob, job_id).available_at = func.now()
            archive_worker.main(["publish", "--once"])
            archive_worker.main(["consume", "--once"])
        assert attempts == [1, 2, 3]
        assert len(broker.dead) == 2  # One disabled account and one exhausted job.
        assert len(broker.acked) == 2
        result = client.get(PREFIX + path + "/" + str(job_id)).json()
        assert (result["status"], result["error_code"]) == ("failed", "ARTIFACT_UNAVAILABLE")
