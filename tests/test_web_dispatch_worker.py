"""Unified outbox publish: generation + archive in one process."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from server.web import archive_worker, dispatch_worker, generation_worker, task_dispatch
from server.web.config import DatabaseSettings


class DispatchBroker:
    """In-memory stand-in for one BlockingConnection + channel."""

    def __init__(self):
        self.declared: list[str] = []
        self.confirmed = False
        self.slept = 0

    def channel(self):
        return self

    def close(self):
        pass

    def queue_declare(self, *, queue, durable, arguments=None):
        assert durable
        self.declared.append(queue)
        if queue.endswith(".dead"):
            return
        assert arguments["x-dead-letter-routing-key"] == queue + ".dead"

    def confirm_delivery(self):
        self.confirmed = True

    def process_data_events(self, time_limit):
        del time_limit

    def sleep(self, seconds):
        self.slept += 1
        del seconds


def test_publishers_for_kinds_order_and_unknown():
    rows = dispatch_worker.publishers_for(["archive", "generation"])
    assert [queue for queue, _dead, _fn in rows] == [
        archive_worker.QUEUE, generation_worker.QUEUE,
    ]
    with pytest.raises(ValueError, match="Unknown"):
        dispatch_worker.publishers_for(["ask"])


def test_dispatch_publish_once_round_robins_both_kinds(monkeypatch):
    broker = DispatchBroker()
    monkeypatch.setattr(task_dispatch.pika, "BlockingConnection", lambda _: broker)
    calls: list[str] = []

    def gen_pub(sessions, channel):
        assert channel is broker
        calls.append("generation")
        return False

    def arch_pub(sessions, channel):
        calls.append("archive")
        return True  # one published; once still stops after the cycle

    monkeypatch.setitem(dispatch_worker.KIND_PUBLISHERS, "generation", (
        generation_worker.QUEUE, generation_worker.DEAD_QUEUE, gen_pub,
    ))
    monkeypatch.setitem(dispatch_worker.KIND_PUBLISHERS, "archive", (
        archive_worker.QUEUE, archive_worker.DEAD_QUEUE, arch_pub,
    ))

    settings = SimpleNamespace(rabbitmq_url=SecretStr("amqp://unused/test"))
    publishers = dispatch_worker.publishers_for(["generation", "archive"])
    task_dispatch.publish_round_robin(object(), settings, publishers, once=True)

    assert calls == ["generation", "archive"]
    assert broker.confirmed
    assert generation_worker.QUEUE in broker.declared
    assert archive_worker.QUEUE in broker.declared
    assert generation_worker.DEAD_QUEUE in broker.declared
    assert archive_worker.DEAD_QUEUE in broker.declared


def test_dispatch_main_requires_rabbitmq(monkeypatch):
    monkeypatch.setattr(
        dispatch_worker, "DatabaseSettings",
        lambda: DatabaseSettings(database_url="postgresql+psycopg://fixture"),
    )
    with pytest.raises(SystemExit, match="RABBITMQ"):
        dispatch_worker.main(["publish", "--once"])
