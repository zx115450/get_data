from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .models import IdempotencyRecord, SessionRecord, User
from .security import SESSION_COOKIE, content_digest, csrf_matches, token_digest, valid_token

MAX_BODY_BYTES = 2 * 1024 * 1024
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class WebError(Exception):
    def __init__(self, status: int, code: str, message: str, *, retryable: bool = False,
                 headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable
        self.headers = headers


def error_response(request_id: str, error: WebError) -> JSONResponse:
    return JSONResponse(status_code=error.status, headers=error.headers, content={"error": {
        "code": error.code, "message": error.message,
        "retryable": error.retryable, "request_id": request_id,
    }})


class RequestBoundary:
    """Bound JSON bodies before parsing, including requests without Content-Length."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + [
                    (b"x-request-id", request_id.encode("ascii")), (b"cache-control", b"no-store"),
                ]
            await send(message)

        if scope["method"] not in WRITE_METHODS:
            await self.app(scope, receive, send_with_headers)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > MAX_BODY_BYTES:
                error = WebError(413, "BODY_TOO_LARGE", "请求超过 2 MiB 大小限制。")
                await error_response(request_id, error)(scope, receive, send_with_headers)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        served = False

        async def replay() -> Message:
            nonlocal served
            if served:
                return await receive()
            served = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send_with_headers)


def require_origin(request: Request) -> None:
    if request.headers.getlist("origin") != [request.app.state.settings.origin]:
        raise WebError(403, "ORIGIN_REJECTED", "请求来源不受信任。")


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.sessions() as db:
        db.info["request_id"] = request.state.request_id
        yield db


Db = Annotated[Session, Depends(get_db)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_.:-]{1,80}$")]


@dataclass(frozen=True)
class Principal:
    id: UUID
    username: str
    role: str
    token: str
    tenant: str = "default"


def authenticated(request: Request, db: Db) -> Principal:
    token = request.cookies.get(SESSION_COOKIE)
    if token is None or not valid_token(token):
        raise WebError(401, "AUTH_REQUIRED", "请先登录。")
    write = request.method in WRITE_METHODS
    if write:
        require_origin(request)
        csrf = request.headers.getlist("x-csrf-token")
        if len(csrf) != 1 or not csrf_matches(token, csrf[0]):
            raise WebError(403, "CSRF_REJECTED", "安全令牌已失效，请刷新页面后重试。")
    user = session_user(db, token, lock=write)
    if user is None:
        raise WebError(401, "AUTH_REQUIRED", "会话已失效，请重新登录。")
    return Principal(user.id, user.username, user.role, token, user.tenant)


def session_user(db: Session, token: str, *, lock: bool = False) -> User | None:
    statement = select(User).join(SessionRecord, SessionRecord.user_id == User.id).where(
        SessionRecord.token_digest == token_digest(token), SessionRecord.expires_at > func.now(),
        User.enabled.is_(True),
    )
    if lock:
        # Serialize writes against operator disable without serializing all writes by this user.
        statement = statement.with_for_update(read=True, of=User)
    return db.scalar(statement)


Actor = Annotated[Principal, Depends(authenticated)]


def require_admin(actor: Actor) -> Principal:
    if actor.role != "admin":
        raise WebError(403, "ADMIN_REQUIRED", "此操作需要管理员权限。")
    return actor


Admin = Annotated[Principal, Depends(require_admin)]


def not_found() -> WebError:
    return WebError(404, "NOT_FOUND", "未找到对象。")


def version_conflict() -> WebError:
    return WebError(409, "VERSION_CONFLICT", "版本已变化，请刷新后重试。")


def idempotent(db: Session, actor: Principal, operation: str, key: str, request: Request,
               data: BaseModel, write: Callable[[], BaseModel]) -> dict:
    digest = content_digest({"path": request.url.path, "body": data.model_dump(mode="json")})
    identity = (actor.id, operation, key)
    inserted = db.scalar(insert(IdempotencyRecord).values(
        owner_id=actor.id, operation=operation, key=key, digest=digest,
    ).on_conflict_do_nothing().returning(IdempotencyRecord.key))
    record = db.get(IdempotencyRecord, identity)
    if inserted is None:
        if record is None or record.digest != digest:
            raise WebError(409, "IDEMPOTENCY_CONFLICT", "同一个幂等键已用于不同的请求。")
        assert record.response is not None  # reservation and response are committed together
        return record.response
    assert record is not None
    record.response = write().model_dump(mode="json")
    db.commit()
    return record.response
