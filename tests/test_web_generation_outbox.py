"""Generation Outbox: Postgres authority + RabbitMQ wake-up (phase 1)."""
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import func

from server.web import generation_worker
from server.web.app import create_app
from server.web.config import DatabaseSettings, WebSettings
from server.web.generation_records import GenerationJob
from test_web_artifacts import _accepted_plan
from test_web_generation import GENERATOR, VALIDATOR
from test_web_postgres import ORIGIN, PREFIX, _write, web_db


class GenerationBroker:
    """Exercise the Pika channel contract without opening a broker connection."""

    def __init__(self):
        self.messages, self.acked, self.dead = [], [], []
        self.confirmed = False
        self.interrupt_publish = False

    def channel(self):
        return self

    def close(self):
        pass

    def queue_declare(self, *, queue, durable, arguments=None):
        assert durable and queue in (generation_worker.QUEUE, generation_worker.DEAD_QUEUE)
        if queue == generation_worker.QUEUE:
            assert arguments["x-dead-letter-routing-key"] == generation_worker.DEAD_QUEUE

    def confirm_delivery(self):
        self.confirmed = True

    def basic_publish(self, *, exchange, routing_key, mandatory, body, properties):
        assert self.confirmed and mandatory and properties.delivery_mode == 2
        assert exchange == "" and routing_key == generation_worker.QUEUE
        payload = json.loads(body)
        assert set(payload) == {"kind", "job_id", "attempt"}
        assert payload["kind"] == "generation"
        assert "generator_source" not in body.decode() and "validator_source" not in body.decode()
        self.messages.append(body)
        if self.interrupt_publish:
            raise ConnectionError("confirm lost")

    def basic_qos(self, prefetch_count):
        assert prefetch_count == 1

    def consume(self, queue, *, auto_ack, inactivity_timeout):
        assert not auto_ack and queue == generation_worker.QUEUE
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

    def sleep(self, seconds):
        pass


@pytest.fixture
def broker(monkeypatch):
    instance = GenerationBroker()
    from server.web import task_dispatch
    monkeypatch.setattr(task_dispatch.pika, "BlockingConnection", lambda _: instance)
    monkeypatch.setenv("GET_DATA_WEB_RABBITMQ_URL", "amqp://unused/test")
    return instance


def _seed_programs(sessions, run_id):
    from server.web.models import ProblemRevision, Run
    from server.web.security import content_digest
    from sqlalchemy import update

    with sessions.begin() as db:
        run = db.get(Run, run_id)
        revision = db.get(ProblemRevision, (run.problem_id, run.input_revision))
        materials = {**revision.materials, "generator_source": GENERATOR, "validator_source": VALIDATOR}
        db.execute(update(ProblemRevision).where(
            ProblemRevision.problem_id == revision.problem_id,
            ProblemRevision.number == revision.number,
        ).values(materials=materials, digest=content_digest(materials)))


def test_task_dispatch_setting_defaults_to_poll():
    settings = DatabaseSettings(database_url="postgresql+psycopg://fixture")
    assert settings.task_dispatch == "poll"
    outbox = DatabaseSettings(database_url="postgresql+psycopg://fixture", task_dispatch="outbox")
    assert outbox.task_dispatch == "outbox"


def test_generation_outbox_publish_consume_and_lost_confirm(web_db, tmp_path, broker, monkeypatch):
    base_settings, sessions = web_db
    gen_dir = (tmp_path / "generation-outbox").resolve()
    monkeypatch.setenv("GET_DATA_WEB_GENERATION_DIR", str(gen_dir))
    settings = WebSettings(
        database_url=base_settings.database_url,
        origin=ORIGIN,
        generation_dir=gen_dir,
        rabbitmq_url="amqp://unused/test",
        task_dispatch="outbox",
    )
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, run_id = _accepted_plan(client, sessions)
        endpoint = base + "/generation"
        _seed_programs(sessions, run_id)
        created = _write(client, actor["csrf_token"], endpoint, {"plan_revision": 1}, key="outbox-1")
        assert created.status_code == 202, created.text
        job = created.json()
        assert job["status"] == "queued"
        job_id = UUID(job["id"])
        with sessions.begin() as db:
            row = db.get(GenerationJob, job_id)
            assert row.published_at is None and row.attempt == 1

        broker.interrupt_publish = True
        with pytest.raises(SystemExit):
            generation_worker.main(["publish", "--once"])
        with sessions.begin() as db:
            assert db.get(GenerationJob, job_id).published_at is None
        broker.interrupt_publish = False

        generation_worker.main(["publish", "--once"])
        assert len(broker.messages) == 2  # interrupted attempt may still have reached the broker
        with sessions.begin() as db:
            assert db.get(GenerationJob, job_id).published_at is not None

        # Without consume, poll must not be required: stop here would leave it queued.
        status_path = PREFIX + endpoint + "/" + job["id"]
        assert client.get(status_path).json()["status"] == "queued"

        for _ in range(2):
            generation_worker.main(["consume", "--once"])
        assert len(broker.acked) == 2 and not broker.dead
        done = client.get(status_path).json()
        assert done["status"] == "succeeded"
        assert done["data_size_bytes"] > 0
        download = client.get(done["download_path"])
        assert download.status_code == 200


def test_generation_outbox_retry_clears_published_at(web_db, tmp_path, broker, monkeypatch):
    base_settings, sessions = web_db
    gen_dir = (tmp_path / "generation-retry").resolve()
    monkeypatch.setenv("GET_DATA_WEB_GENERATION_DIR", str(gen_dir))
    settings = WebSettings(
        database_url=base_settings.database_url,
        origin=ORIGIN,
        generation_dir=gen_dir,
        rabbitmq_url="amqp://unused/test",
    )
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, run_id = _accepted_plan(client, sessions)
        endpoint = base + "/generation"
        _seed_programs(sessions, run_id)
        created = _write(client, actor["csrf_token"], endpoint, {"plan_revision": 1}, key="retry-1")
        assert created.status_code == 202, created.text
        job_id = UUID(created.json()["id"])
        real_run = generation_worker._run_job
        calls = {"n": 0}

        def flaky(sessions_, settings_, job_id_):
            calls["n"] += 1
            if calls["n"] == 1:
                with sessions_.begin() as db:
                    attempt = db.get(GenerationJob, job_id_).attempt
                generation_worker._fail(
                    sessions_, job_id_, attempt, "GENERATION_PROCESSING_ERROR", "transient", retry=True,
                )
                return
            return real_run(sessions_, settings_, job_id_)

        monkeypatch.setattr(generation_worker, "_run_job", flaky)
        generation_worker.main(["publish", "--once"])
        generation_worker.main(["consume", "--once"])
        with sessions.begin() as db:
            job = db.get(GenerationJob, job_id)
            assert job.status == "queued" and job.attempt == 2
            assert job.published_at is None
            job.available_at = func.now()
        assert len(broker.acked) == 1

        generation_worker.main(["publish", "--once"])
        generation_worker.main(["consume", "--once"])
        assert calls["n"] == 2
        assert client.get(PREFIX + endpoint + "/" + str(job_id)).json()["status"] == "succeeded"


def test_generation_poll_role_still_claims_without_broker(web_db, tmp_path):
    base_settings, sessions = web_db
    settings = WebSettings(
        database_url=base_settings.database_url,
        origin=ORIGIN,
        generation_dir=tmp_path / "generation-poll",
        task_dispatch="poll",
    )
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, base, run_id = _accepted_plan(client, sessions)
        endpoint = base + "/generation"
        _seed_programs(sessions, run_id)
        created = _write(client, actor["csrf_token"], endpoint, {"plan_revision": 1}, key="poll-1")
        assert created.status_code == 202, created.text
        assert generation_worker.tick(sessions, settings)
        assert client.get(PREFIX + endpoint + "/" + created.json()["id"]).json()["status"] == "succeeded"
