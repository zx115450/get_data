from __future__ import annotations

import json
from functools import partial
from time import monotonic
from uuid import UUID

import anyio
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .event_cursor import needs_snapshot, parse_cursor
from .http import WebError, session_user
from .models import Run, RunEvent
from .schemas import EventInfo
from .security import SESSION_COOKIE, valid_token
from .workspace import Cursor, owned

router = APIRouter(tags=["runs"])
BATCH_LIMIT = 100


def _read_events(sessions, token: str, run_id: UUID, after: int) -> tuple[int, list[EventInfo]]:
    # Close the connection before any wait/yield; authenticate again every batch.
    with sessions() as db:
        user = session_user(db, token)
        if user is None:
            raise WebError(401, "AUTH_REQUIRED", "会话已失效，请重新登录。")
        run = owned(db, Run, run_id, user.id, shared=True)
        records = db.scalars(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.seq > after)
                             .order_by(RunEvent.seq).limit(BATCH_LIMIT)).all()
        return run.last_event_seq, [EventInfo.model_validate(item) for item in records]


@router.get("/runs/{run_id}/events/stream", response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {}}}})
async def stream_events(run_id: UUID, request: Request, after: Cursor = 0):
    token = request.cookies.get(SESSION_COOKIE)
    if token is None or not valid_token(token):
        raise WebError(401, "AUTH_REQUIRED", "请先登录。")
    try:
        position = parse_cursor(run_id, request.headers.get("last-event-id"), after)
    except ValueError:
        raise WebError(400, "INVALID_EVENT_CURSOR", "事件游标无效，请重新获取运行快照。") from None
    read = partial(_read_events, request.app.state.sessions, token, run_id)
    initial = await anyio.to_thread.run_sync(read, position)

    async def stream():
        cursor = position
        end, events = initial
        touched = monotonic()
        yield "retry: 2500\n\n"
        while True:
            if needs_snapshot(cursor, end, [event.seq for event in events]):
                cursor = end
                data = json.dumps({"run_id": str(run_id), "after": cursor})
                yield f"id: {run_id}:{cursor}\nevent: snapshot_required\ndata: {data}\n\n"
                touched = monotonic()
            else:
                for event in events:
                    cursor = event.seq
                    yield f"id: {run_id}:{cursor}\nevent: run_event\ndata: {event.model_dump_json()}\n\n"
                    touched = monotonic()
            if monotonic() - touched >= 15:
                yield ": heartbeat\n\n"
                touched = monotonic()
            if await request.is_disconnected():
                return
            if len(events) < BATCH_LIMIT:
                await anyio.sleep(1)
            try:
                end, events = await anyio.to_thread.run_sync(read, cursor)
            except (WebError, SQLAlchemyError):
                # Status and ownership can change after headers have already been sent.
                # Reconnecting performs the same checks again before streaming.
                return

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })

