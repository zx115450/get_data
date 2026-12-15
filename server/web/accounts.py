import hmac
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StrictBool, field_validator
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from .auth import PASSWORDS
from .http import Admin, Db, IdempotencyKey, WebError, idempotent, not_found
from .models import AuditLog, SessionRecord, User
from .schemas import Input, Text, Username

router = APIRouter(prefix="/admin/users", tags=["admin"])

_PASSWORD_LETTER = re.compile(r"[A-Za-z]")
_PASSWORD_DIGIT = re.compile(r"[0-9]")


class NewAccount(Input):
    username: Username
    password: Annotated[Text, Field(min_length=6, max_length=256, repr=False)]

    @field_validator("password")
    @classmethod
    def simple_password(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("密码不能为空白")
        if "\x00" in value:
            raise ValueError("密码不能包含 NUL")
        if _PASSWORD_LETTER.search(value) is None or _PASSWORD_DIGIT.search(value) is None:
            raise ValueError("密码须同时包含字母和数字")
        return value


class AccountStatus(Input):
    enabled: StrictBool


class CreateIdentity(BaseModel):
    username: str
    password_tag: str


class AccountInfo(BaseModel):
    user_id: UUID
    username: str
    role: Literal["user", "admin"]
    enabled: bool


@router.post("", status_code=201, response_model=AccountInfo)
def create_account(body: NewAccount, actor: Admin, db: Db, request: Request, key: IdempotencyKey):
    name = body.username.lower()
    # Bind same-session retries without storing a fast, offline-verifiable password digest.
    tag = hmac.digest(actor.token.encode(), body.password.encode(), "sha256").hex()

    def write():
        user_id = db.scalar(insert(User).values(username=name, role="user", tenant=actor.tenant, password_hash=PASSWORDS.hash(body.password))
                            .on_conflict_do_nothing(index_elements=[User.username]).returning(User.id))
        if user_id is None:
            raise WebError(409, "USERNAME_TAKEN", "该账号已存在。")
        db.add(AuditLog(actor_id=actor.id, target_id=user_id, request_id=request.state.request_id,
                        action="admin.create_user", result="success"))
        return AccountInfo(user_id=user_id, username=name, role="user", enabled=True)

    return idempotent(db, actor, "admin_create_user", key, request, CreateIdentity(username=name, password_tag=tag), write)


@router.post("/{user_id}/status", response_model=AccountInfo)
def set_status(user_id: UUID, body: AccountStatus, actor: Admin, db: Db, request: Request, key: IdempotencyKey):
    def write():
        user = db.scalar(select(User).where(User.id == user_id, User.tenant == actor.tenant, User.role == "user").with_for_update())
        if user is None:
            raise not_found()
        if user.enabled != body.enabled:
            user.enabled = body.enabled
            if not user.enabled:
                db.execute(delete(SessionRecord).where(SessionRecord.user_id == user.id))
            db.add(AuditLog(actor_id=actor.id, target_id=user.id, request_id=request.state.request_id,
                            action="admin.enable_user" if user.enabled else "admin.disable_user", result="success"))
        return AccountInfo(user_id=user.id, username=user.username, role=user.role, enabled=user.enabled)

    return idempotent(db, actor, "admin_set_status", key, request, body, write)
