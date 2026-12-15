"""Publish durable archive intents to RabbitMQ, or consume and verify their files."""
from __future__ import annotations

import argparse
import logging
import time
from datetime import timedelta
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from .artifact_records import ArchiveJob
from .artifacts import store_approved_files
from .config import DatabaseSettings
from .database import connect
from .http import WebError
from .models import User
from . import task_dispatch

QUEUE = "get_data.archive.v1"
DEAD_QUEUE = QUEUE + ".dead"
RETRY_DELAYS = (5, 30)
log = logging.getLogger(__name__)


class Delivery(BaseModel, extra="forbid"):
    job_id: UUID
    attempt: int = Field(ge=1, strict=True)


def publish_one(sessions, channel) -> bool:
    # The job row is also the outbox. An uncertain broker confirm rolls back the
    # marker; the same (job_id, attempt) can safely be published again.
    with sessions.begin() as db:
        job = db.scalar(select(ArchiveJob).where(
            ArchiveJob.status == "queued", ArchiveJob.published_at.is_(None),
            ArchiveJob.available_at <= func.now(),
        ).order_by(ArchiveJob.available_at, ArchiveJob.id).limit(1).with_for_update(skip_locked=True))
        if job is None:
            return False
        message = Delivery(job_id=job.id, attempt=job.attempt)
        task_dispatch.publish_message(
            channel,
            queue=QUEUE,
            body=message.model_dump_json().encode(),
            message_id=f"{job.id}:{job.attempt}",
            correlation_id=job.request_id,
        )
        job.published_at = func.clock_timestamp()
    return True


def process_delivery(sessions, settings, message: Delivery) -> bool:
    # Make the running state visible. Redelivery after either transaction can
    # resume the same attempt or observe its committed result.
    with sessions.begin() as db:
        job = db.get(ArchiveJob, message.job_id, with_for_update=True)
        if job is None:
            return False
        if message.attempt > job.attempt:
            return False
        if job.attempt != message.attempt or job.status == "succeeded":
            return True
        if job.status == "failed":
            return False
        if job.published_at is None:
            return True  # A rolled-back publication will be sent again by the relay.
        job.status = "running"

    with sessions.begin() as db:
        job = db.get(ArchiveJob, message.job_id, with_for_update=True)
        if job.attempt != message.attempt:
            return True
        if job.status != "running":
            return job.status != "failed"
        db.info["request_id"] = job.request_id
        try:
            with db.begin_nested():
                enabled = db.scalar(select(User.enabled).where(User.id == job.owner_id).with_for_update(read=True))
                if not enabled:
                    raise WebError(403, "OWNER_DISABLED", "归档账号已停用。")
                store_approved_files(db, job, settings)
        except SQLAlchemyError:
            raise  # Connection loss: leave the message unacknowledged.
        except WebError as error:
            code, retry = error.code, error.retryable
        except Exception as error:
            log.error("Archive job %s failed (%s)", job.id, type(error).__name__)
            code, retry = "ARCHIVE_PROCESSING_ERROR", True
        else:
            job.status, job.error_code = "succeeded", None
            return True

        job.error_code = code
        if retry and job.attempt <= len(RETRY_DELAYS):
            job.available_at = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=RETRY_DELAYS[job.attempt - 1])
            job.attempt += 1
            job.published_at = None
            job.status = "queued"
            return True  # A new outbox entry is committed before ACK of this attempt.
        job.status = "failed"
        return False


def consume(sessions, settings, connection, channel, once):
    task_dispatch.consume_loop(
        sessions, settings, connection, channel,
        queue=QUEUE,
        parse_delivery=Delivery.model_validate_json,
        process_delivery=process_delivery,
        once=once,
    )


def run(sessions, settings, role, once):
    task_dispatch.run_broker(
        sessions, settings, role, once,
        queue=QUEUE,
        dead_queue=DEAD_QUEUE,
        publish_one=publish_one,
        parse_delivery=Delivery.model_validate_json,
        process_delivery=process_delivery,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("publish", "consume"))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    try:
        settings = DatabaseSettings()
    except ValidationError:
        parser.exit(2, "Invalid archive worker configuration.\n")
    if settings.rabbitmq_url is None:
        parser.exit(2, "Set GET_DATA_WEB_RABBITMQ_URL for the archive worker.\n")
    engine, sessions = connect(settings)
    try:
        task_dispatch.broker_main_loop(
            role=args.role,
            once=args.once,
            label="Archive",
            run_once=lambda: run(sessions, settings, args.role, args.once),
        )
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
