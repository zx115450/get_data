"""Authorized Ask turns and owner-scoped incremental model replies."""
import json
from datetime import datetime
from functools import partial
from time import monotonic
from typing import Annotated, Literal, NamedTuple
from uuid import UUID

import anyio
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_serializer
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import load_only

from .ask_choices import MAX_ASK_TEXT_BYTES
from .ask_context import ask_input, resolve_workspace_context
from .ask_prompt import ask_input_digest
from .event_cursor import parse_cursor
from .http import Actor, Db, IdempotencyKey, WebError, idempotent, not_found, session_user, version_conflict
from .models import AskTurn, Conversation, Message, Problem, ProblemRevision
from .runs import _planning_config
from .schemas import ChoicesBlock, MessageInfo, NewMessage, PositiveVersion
from .security import SESSION_COOKIE, valid_token
from .workspace import append_message, owned

router = APIRouter(tags=["ask"])
FAILURE_MESSAGES = {
    "ASK_CONTEXT_CHANGED": "工作台更新后，本轮发送内容与提交时不同。请重新预览并发送提问。",
    "ASK_INTERRUPTED": "回答中断，未取得完整结果。可重新提交问题。",
    "ASK_CANCELLED": "已停止本轮回答。",
    "ASK_PROVIDER_FAILED": "模型服务返回失败。请检查模型配置后重新提交。",
    "ASK_INCOMPLETE": "模型未完成回答。可缩小问题范围后重新提交。",
    "ASK_EMPTY_REPLY": "模型没有返回回答正文。可调整问题后重新提交。",
    "ASK_OUTPUT_LIMIT": "回答超过 64 KiB 上限。请缩小问题范围后重新提交。",
}


class NewAsk(NewMessage):
    input_revision: PositiveVersion
    config_revision: PositiveVersion
    acknowledge_external_model: StrictBool
    workspace_context_version: PositiveVersion | None = None
    include_history: StrictBool = True
    preview_digest: Annotated[str, Field(strict=True, min_length=64, max_length=64, pattern=r"^[0-9a-f]+$")] | None = None

    @model_serializer(mode="wrap")
    def canonical_request(self, handler):
        # Existing idempotency receipts were hashed before these optional controls existed.
        body = handler(self)
        if self.workspace_context_version is None:
            body.pop("workspace_context_version", None)
        if self.include_history:
            body.pop("include_history", None)
        if self.preview_digest is None:
            body.pop("preview_digest", None)
        return body


class AskInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: Literal["queued", "running", "completed", "failed"]
    user_seq: int
    assistant_seq: int | None
    input_revision: PositiveVersion | None = None
    workspace_context_version: PositiveVersion | None = None
    include_history: bool = True


@router.post("/conversations/{conversation_id}/ask", status_code=201, response_model=AskInfo)
def create_ask(conversation_id: UUID, body: NewAsk, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    def write():
        conversation = owned(db, Conversation, conversation_id, actor.id, lock=True)
        if not body.acknowledge_external_model:
            raise WebError(422, "MODEL_CONSENT_REQUIRED", "请明确同意本轮 Ask 的资料发送范围。")
        problem = owned(db, Problem, conversation.problem_id, actor.id, shared=True)
        config = _planning_config(db, actor.id)
        if problem.current_revision != body.input_revision or config.id != body.config_revision:
            raise version_conflict()
        context = resolve_workspace_context(db, actor.id, conversation_id, body.input_revision, body.workspace_context_version)
        active = db.scalar(select(AskTurn.id).where(AskTurn.conversation_id == conversation_id,
                                                   AskTurn.status.in_(("queued", "running"))))
        if active is not None:
            raise WebError(409, "ASK_ACTIVE", "请等待本会话正在处理的 Ask 完成。")
        revision = db.get(ProblemRevision, (problem.id, body.input_revision))
        try:
            instructions, payload = ask_input(
                db, conversation_id, revision, None, body.text,
                owner_id=actor.id, workspace_context=context, include_history=body.include_history,
                tool_loop=getattr(request.app.state.settings, "ask_tool_loop", "off"),
            )
        except ValueError:
            raise WebError(422, "ASK_INPUT_INVALID", "本轮所选资料和问题超出 Ask 输入范围，请缩短后重试。") from None
        authorized_digest = ask_input_digest(instructions, payload)
        if body.preview_digest is not None and authorized_digest != body.preview_digest:
            raise WebError(409, "ASK_CONTEXT_CHANGED", "本轮发送内容与预览时不同，请重新预览并确认。")
        message = append_message(db, conversation_id, "user", body.text)
        turn = AskTurn(conversation_id=conversation_id, problem_id=problem.id, owner_id=actor.id,
                       input_revision=body.input_revision, config_revision=config.id, user_seq=message.seq, status="queued",
                       workspace_context_version=body.workspace_context_version, include_history=body.include_history,
                       authorized_input_digest=authorized_digest, request_id=request.state.request_id)
        db.add(turn)
        db.flush()
        return AskInfo.model_validate(turn)

    return idempotent(db, actor, "create_ask", key, request, body, write)


@router.get("/conversations/{conversation_id}/ask/latest", response_model=AskInfo | None)
def latest_ask(conversation_id: UUID, actor: Actor, db: Db):
    owned(db, Conversation, conversation_id, actor.id)
    return db.scalar(select(AskTurn).options(load_only(AskTurn.id, AskTurn.status, AskTurn.user_seq,
                                                       AskTurn.assistant_seq, AskTurn.input_revision,
                                                       AskTurn.workspace_context_version, AskTurn.include_history))
                     .where(AskTurn.conversation_id == conversation_id, AskTurn.owner_id == actor.id)
                     .order_by(AskTurn.user_seq.desc()).limit(1))


@router.post("/conversations/{conversation_id}/ask/{turn_id}/cancel", response_model=AskInfo)
def cancel_ask(conversation_id: UUID, turn_id: UUID, actor: Actor, db: Db):
    owned(db, Conversation, conversation_id, actor.id, lock=True)
    turn = db.scalar(select(AskTurn).where(
        AskTurn.id == turn_id, AskTurn.conversation_id == conversation_id, AskTurn.owner_id == actor.id,
    ).with_for_update())
    if turn is None:
        raise not_found()
    if turn.status in {"queued", "running"}:
        turn.status = "failed"
        turn.error_code = "ASK_CANCELLED"
        turn.finished_at = func.clock_timestamp()
        db.commit()
    return AskInfo.model_validate(turn)


class AskCompletion(BaseModel):
    seq: int
    created_at: datetime
    end: int
    choices: ChoicesBlock | None = None


class _Update(NamedTuple):
    status: str
    end: int
    suffix: str
    completion: dict | None
    code: str | None


def _start_offset(turn_id: UUID, after: str, header: str | None) -> tuple[int, bool]:
    """A resumed offset counts Unicode code points in the public, committed text."""
    try:
        if header is not None:
            offset = parse_cursor(turn_id, header, 0)
        elif len(after) <= 5 and after.isascii() and after.isdecimal():
            offset = int(after)
        else:
            raise ValueError
        if offset <= MAX_ASK_TEXT_BYTES:
            return offset, False
    except ValueError:
        pass
    return 0, True


def _read(sessions, token, conversation_id, turn_id, compact, offset):
    with sessions() as db:
        user = session_user(db, token)
        if user is None:
            raise WebError(401, "AUTH_REQUIRED", "会话已失效，请重新登录。")
        row = db.execute(select(AskTurn.status, AskTurn.assistant_seq, AskTurn.error_code,
                                func.char_length(AskTurn.draft_text), func.substr(AskTurn.draft_text, offset + 1))
                         .where(AskTurn.id == turn_id, AskTurn.conversation_id == conversation_id,
                                AskTurn.owner_id == user.id)).one_or_none()
        if row is None:
            raise not_found()
        status, assistant_seq, code, end, suffix = row
        final = None
        if status == "completed":
            if compact:
                created, blocks = db.execute(select(Message.created_at, Message.blocks)
                                             .where(Message.conversation_id == conversation_id,
                                                    Message.seq == assistant_seq)).one()
                choices = next((block for block in blocks or () if isinstance(block, dict)
                                and block.get("type") == "choices"), None)
                completion = AskCompletion(seq=assistant_seq, created_at=created, choices=choices, end=end)
                final = completion.model_dump(mode="json", exclude_none=True)
            else:
                message = MessageInfo.model_validate(db.get(Message, (conversation_id, assistant_seq)))
                final = {"message": message.model_dump(mode="json")}
        return _Update(status, end, suffix, final, code)


def _event(name, payload, event_id=None):
    prefix = f"id: {event_id}\n" if event_id else ""
    return f"{prefix}event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.get("/conversations/{conversation_id}/ask/{turn_id}/stream", response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {}}}})
async def stream_ask(conversation_id: UUID, turn_id: UUID, request: Request, after: str | None = None):
    token = request.cookies.get(SESSION_COOKIE)
    if not token or not valid_token(token):
        raise WebError(401, "AUTH_REQUIRED", "请先登录。")
    compact = after is not None
    offset, reset = _start_offset(turn_id, after, request.headers.get("last-event-id")) if compact else (0, False)
    read = partial(_read, request.app.state.sessions, token, conversation_id, turn_id, compact)
    initial = await anyio.to_thread.run_sync(read, offset)
    if offset > initial.end:
        offset, reset = 0, True
        initial = await anyio.to_thread.run_sync(read, offset)

    async def stream():
        state = initial
        sent = offset
        touched = monotonic()
        yield "retry: 1000\n\n"
        if reset:
            yield _event("reset", {}, f"{turn_id}:0")
        while True:
            status, end, suffix, final, code = state
            if suffix:
                payload = {"text": suffix}
                if compact:
                    payload.update(start=sent, end=end)
                yield _event("delta", payload, f"{turn_id}:{end}" if compact else None)
                sent = end
                touched = monotonic()
            if status == "completed":
                yield _event("done", final)
                return
            if status == "failed":
                yield _event("failed", {"code": code, "message": FAILURE_MESSAGES.get(code, "本轮回答未完成。")})
                return
            if await request.is_disconnected():
                return
            if monotonic() - touched >= 15:
                yield ": heartbeat\n\n"
                touched = monotonic()
            await anyio.sleep(0.05)
            try:
                state = await anyio.to_thread.run_sync(read, sent)
            except WebError as error:
                yield _event("failed", {"code": error.code, "message": error.message})
                return
            except SQLAlchemyError:
                return  # EventSource reconnects and authenticates before replay.

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })

