"""Unified outbox publisher for generation + archive (Ask/Plan later).

Consumers stay in their own workers; this process only scans unpublished rows
and confirms them to RabbitMQ.
"""
from __future__ import annotations

import argparse
import logging

from pydantic import ValidationError

from . import archive_worker, generation_worker, task_dispatch
from .config import DatabaseSettings
from .database import connect

log = logging.getLogger(__name__)

KIND_PUBLISHERS = {
    "generation": (
        generation_worker.QUEUE,
        generation_worker.DEAD_QUEUE,
        generation_worker.publish_one,
    ),
    "archive": (
        archive_worker.QUEUE,
        archive_worker.DEAD_QUEUE,
        archive_worker.publish_one,
    ),
}


def publishers_for(kinds: list[str]) -> list[tuple[str, str, task_dispatch.PublishOne]]:
    """Resolve ordered ``(queue, dead_queue, publish_one)`` rows; raises on unknown kind."""
    unknown = [kind for kind in kinds if kind not in KIND_PUBLISHERS]
    if unknown:
        raise ValueError(f"Unknown kind(s): {', '.join(unknown)}")
    return [KIND_PUBLISHERS[kind] for kind in kinds]


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("publish",), help="目前仅支持统一 publish")
    parser.add_argument(
        "--kinds",
        default="generation,archive",
        help="逗号分隔：generation,archive（后续可加 ask,plan）",
    )
    parser.add_argument("--once", action="store_true", help="每类最多尝试一轮后退出")
    args = parser.parse_args(argv)
    try:
        settings = DatabaseSettings()
    except ValidationError:
        raise SystemExit("Invalid dispatch worker configuration.\n") from None
    if settings.rabbitmq_url is None:
        raise SystemExit("Set GET_DATA_WEB_RABBITMQ_URL for the dispatch worker.\n")
    kinds = [item.strip() for item in args.kinds.split(",") if item.strip()]
    try:
        publishers = publishers_for(kinds)
    except ValueError as error:
        raise SystemExit(f"{error}\n") from None
    engine, sessions = connect(settings)
    try:
        task_dispatch.broker_main_loop(
            role="publish",
            once=args.once,
            label="Dispatch",
            run_once=lambda: task_dispatch.publish_round_robin(
                sessions, settings, publishers, once=args.once,
            ),
        )
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
