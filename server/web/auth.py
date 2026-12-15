from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import case, delete, or_, select
from sqlalchemy.dialects.postgresql import insert

from .http import Actor, Db, Principal, WebError, require_origin
from .models import AuditLog, LoginBucket, SessionRecord, User
from .schemas import Identity, Login
from .security import SESSION_COOKIE, SESSION_SECONDS, csrf_token, new_token, token_digest, valid_token

router = APIRouter(prefix="/auth", tags=["auth"])
PASSWORDS = PasswordHasher()
WINDOW_SECONDS = 60


def _rate_allowed(db: Db, scope: str, value: str, window: int, limit: int) -> bool:
    key = hashlib.sha256(f"{scope}:{value}".encode("utf-8")).hexdigest()
    statement = insert(LoginBucket).values(key=key, window=window, count=1)
    accepted = db.scalar(statement.on_conflict_do_update(
        index_elements=[LoginBucket.key],
        set_={"window": window, "count": case((LoginBucket.window < window, 1),
                                               else_=LoginBucket.count + 1)},
        where=or_(LoginBucket.window < window, (LoginBucket.window == window) & (LoginBucket.count < limit)),
    ).returning(LoginBucket.count))
    return accepted is not None


def _identity(actor: Principal) -> Identity:
    return Identity(id=actor.id, username=actor.username, role=actor.role, csrf_token=csrf_token(actor.token))


@router.post("/login", response_model=Identity, dependencies=[Depends(require_origin)])
def login(body: Login, request: Request, response: Response, db: Db):
    username = body.username.lower()
    ip = request.client.host if request.client else "unknown"
    window = int(time.time()) // WINDOW_SECONDS
    allowed = _rate_allowed(db, "ip", ip, window, 20) and _rate_allowed(db, "account", username, window, 5)
    if not allowed:
        db.add(AuditLog(request_id=request.state.request_id, action="login", result="rate_limited"))
        db.commit()
        raise WebError(429, "LOGIN_RATE_LIMITED", "尝试过于频繁，请稍后再试。", retryable=True,
                       headers={"Retry-After": str(WINDOW_SECONDS)})
    # Release database locks and the pooled connection before running the password hash.
    user = db.scalar(select(User).where(User.username == username))
    stored_hash = user.password_hash if user is not None else request.app.state.dummy_password_hash
    db.commit()
    try:
        verified = PASSWORDS.verify(stored_hash, body.password)
    except (InvalidHashError, VerificationError):
        verified = False
    current = None
    if user is not None and verified and user.enabled:
        current = db.scalar(select(User).where(User.id == user.id).with_for_update()
                            .execution_options(populate_existing=True))
    if current is None or not current.enabled or current.password_hash != stored_hash:
        db.add(AuditLog(target_id=user.id if user else None, request_id=request.state.request_id,
                        action="login", result="rejected"))
        db.commit()
        raise WebError(401, "INVALID_CREDENTIALS", "用户名或密码不正确。")

    old_token = request.cookies.get(SESSION_COOKIE)
    if old_token is not None and valid_token(old_token):
        db.execute(delete(SessionRecord).where(SessionRecord.token_digest == token_digest(old_token),
                                               SessionRecord.user_id == current.id))
    token = new_token()
    db.add(SessionRecord(token_digest=token_digest(token), user_id=current.id,
                         expires_at=datetime.now(timezone.utc) + timedelta(seconds=SESSION_SECONDS)))
    db.add(AuditLog(actor_id=current.id, target_id=current.id, request_id=request.state.request_id,
                    action="login", result="success"))
    db.commit()
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, path="/api/v1",
                        secure=request.app.state.settings.secure_cookie, httponly=True, samesite="lax")
    return _identity(Principal(current.id, current.username, current.role, token))


@router.get("/me", response_model=Identity)
def me(actor: Actor):
    return _identity(actor)


@router.post("/logout", status_code=204)
def logout(actor: Actor, db: Db, request: Request, response: Response):
    db.execute(delete(SessionRecord).where(SessionRecord.token_digest == token_digest(actor.token)))
    db.add(AuditLog(actor_id=actor.id, target_id=actor.id, request_id=request.state.request_id,
                    action="logout", result="success"))
    db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/api/v1", secure=request.app.state.settings.secure_cookie,
                           httponly=True, samesite="lax")
