"""Shared RabbitMQ outbox helpers for generation / archive (and future Ask/Plan).

Postgres remains the business authority; this module only wakes workers.
Message bodies must stay small (kind + job_id + attempt) — never materials or keys.
"""
from __future__ import annotations

import logging
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Any, Callable

import pika
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

log = logging.getLogger(__name__)

ProcessDelivery = Callable[..., bool]
PublishOne = Callable[[Any, Any], bool]


def connection_params(rabbitmq_url: str) -> pika.URLParameters:
    params = pika.URLParameters(rabbitmq_url)
    if params.ssl_options:
        params.ssl_options = pika.SSLOptions(ssl.create_default_context(), params.host)
    params.heartbeat = 30
    params.blocked_connection_timeout = 15
    return params


def declare_queue(channel, queue: str, dead_queue: str) -> None:
    channel.queue_declare(queue=dead_queue, durable=True)
    channel.queue_declare(queue=queue, durable=True, arguments={
        "x-queue-type": "classic",
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": dead_queue,
    })


def publish_message(
    channel,
    *,
    queue: str,
    body: bytes,
    message_id: str,
    correlation_id: str | None,
) -> None:
    channel.basic_publish(
        exchange="",
        routing_key=queue,
        mandatory=True,
        body=body,
        properties=pika.BasicProperties(
            delivery_mode=2,
            content_type="application/json",
            message_id=message_id,
            correlation_id=correlation_id,
        ),
    )


def consume_loop(
    sessions,
    settings,
    connection,
    channel,
    *,
    queue: str,
    parse_delivery: Callable[[bytes], Any],
    process_delivery: ProcessDelivery,
    once: bool,
) -> None:
    """AMQP consume with heartbeat servicing while work runs off the I/O thread."""
    channel.basic_qos(prefetch_count=1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        for frame, _, body in channel.consume(queue, auto_ack=False, inactivity_timeout=1):
            if frame is not None:
                try:
                    message = parse_delivery(body)
                except ValidationError:
                    accepted = False
                else:
                    work = pool.submit(process_delivery, sessions, settings, message)
                    while not work.done():
                        connection.process_data_events(time_limit=0.2)
                    accepted = work.result()
                if accepted:
                    channel.basic_ack(frame.delivery_tag)
                else:
                    channel.basic_reject(frame.delivery_tag, requeue=False)
            if once:
                return


def publish_until_idle(
    sessions,
    connection,
    channel,
    publish_one: PublishOne,
    *,
    once: bool,
) -> None:
    channel.confirm_delivery()
    while True:
        published = publish_one(sessions, channel)
        if once:
            return
        if not published:
            connection.sleep(1)
        else:
            connection.process_data_events(time_limit=0)


def run_broker(
    sessions,
    settings,
    role: str,
    once: bool,
    *,
    queue: str,
    dead_queue: str,
    publish_one: PublishOne,
    parse_delivery: Callable[[bytes], Any],
    process_delivery: ProcessDelivery,
) -> None:
    """Single-queue publish or consume session (reconnect is the caller's job)."""
    url = settings.rabbitmq_url.get_secret_value()
    with closing(pika.BlockingConnection(connection_params(url))) as connection:
        channel = connection.channel()
        declare_queue(channel, queue, dead_queue)
        if role == "consume":
            consume_loop(
                sessions, settings, connection, channel,
                queue=queue, parse_delivery=parse_delivery,
                process_delivery=process_delivery, once=once,
            )
            return
        if role != "publish":
            raise ValueError(f"unsupported broker role: {role}")
        publish_until_idle(sessions, connection, channel, publish_one, once=once)


def publish_round_robin(
    sessions,
    settings,
    publishers: list[tuple[str, str, PublishOne]],
    *,
    once: bool,
) -> None:
    """One connection; each cycle tries every outbox kind until all are idle.

    ``publishers`` items are ``(queue, dead_queue, publish_one)``.
    """
    if not publishers:
        return
    url = settings.rabbitmq_url.get_secret_value()
    with closing(pika.BlockingConnection(connection_params(url))) as connection:
        channel = connection.channel()
        for queue, dead_queue, _ in publishers:
            declare_queue(channel, queue, dead_queue)
        channel.confirm_delivery()
        while True:
            any_published = False
            for _queue, _dead, publish_one in publishers:
                if publish_one(sessions, channel):
                    any_published = True
                    connection.process_data_events(time_limit=0)
            if once:
                return
            if not any_published:
                connection.sleep(1)


def broker_main_loop(
    *,
    role: str,
    once: bool,
    label: str,
    run_once: Callable[[], None],
) -> None:
    """Reconnect wrapper shared by generation / archive / dispatch CLIs."""
    while True:
        try:
            run_once()
            return
        except (pika.exceptions.AMQPError, SQLAlchemyError, OSError) as error:
            log.warning("%s %s unavailable (%s)", label, role, type(error).__name__)
            if once:
                raise SystemExit(1) from None
            time.sleep(3)
