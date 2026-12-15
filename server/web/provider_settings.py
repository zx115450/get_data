"""Read and revise the authenticated user's model endpoint and credential."""
from __future__ import annotations

import hmac
import json
from time import monotonic
from typing import Annotated

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import select

from .http import Actor, Db, IdempotencyKey, WebError, idempotent, session_user, version_conflict
from .models import IdempotencyRecord, ModelConfigRevision, User
from .provider_client import (
    PERSONAL_PROVIDER, canonical_base_url, check_personal_endpoint, credential_cipher, open_key, provider_http,
    seal_key, valid_model_id,
)
from .schemas import Input
from .security import content_digest

router = APIRouter(tags=["model-settings"])


class ProviderInput(Input):
    base_url: Annotated[str, Field(min_length=1, max_length=512)]
    api_key: Annotated[SecretStr | None, Field(repr=False)] = None

    @field_validator("base_url")
    @classmethod
    def normalize_url(cls, value):
        return canonical_base_url(value)


class SaveProvider(ProviderInput):
    model: Annotated[str, Field(min_length=1, max_length=160)]

    @field_validator("model")
    @classmethod
    def check_id(cls, value):
        if not valid_model_id(value):
            raise ValueError("模型 ID 无效。")
        return value


class ProviderInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    base_url: str
    model: str


class Models(BaseModel):
    models: list[str]


class SaveIdentity(BaseModel):
    base_url: str
    model: str
    credential_tag: str | None


def _current(db, owner_id):
    return db.scalar(select(ModelConfigRevision).where(ModelConfigRevision.owner_id == owner_id)
                     .order_by(ModelConfigRevision.id.desc()).limit(1))


def _submitted(body):
    value = body.api_key.get_secret_value().strip() if body.api_key is not None else ""
    if not value:
        return None
    if len(value) > 4096 or not value.isascii() or any(not 33 <= ord(c) <= 126 for c in value):
        raise WebError(422, "INVALID_PROVIDER_KEY", "API Key 格式无效。")
    if value in body.base_url:
        raise WebError(422, "INVALID_PROVIDER_URL", "请在独立的 API Key 字段中填写凭证。")
    return value


def _resolve_key(settings, db, owner_id, base_url, submitted):
    if submitted:
        return submitted, None
    current = _current(db, owner_id)
    if current is None or current.base_url != base_url:
        raise WebError(422, "PROVIDER_KEY_REQUIRED", "当前 API 地址没有已保存的密钥，请输入 API Key。")
    return open_key(settings, current, owner_id, base_url), current.id


def _fetch_models(base_url: str, api_key: str) -> Models:
    failure = WebError(502, "PROVIDER_MODELS_UNAVAILABLE", "模型服务未返回可用的模型列表，请核对地址和凭证。")
    limit = 1024 * 1024
    deadline = monotonic() + 25
    try:
        with provider_http(base_url, api_key) as client, client.stream("GET", base_url + "/models") as response:
            if response.status_code != 200 or response.headers.get("content-encoding", "identity").lower() != "identity":
                raise failure
            raw = bytearray()
            for chunk in response.iter_raw():
                if len(raw) + len(chunk) > limit or monotonic() > deadline:
                    raise failure
                raw.extend(chunk)
        document = json.loads(raw)
    except (httpx.HTTPError, ValueError, RecursionError):
        raise failure from None
    rows = document.get("data") if isinstance(document, dict) else None
    if not isinstance(rows, list) or len(rows) > 8192:
        raise failure
    ids = [row["id"] for row in rows if isinstance(row, dict) and valid_model_id(row.get("id"))
           and api_key not in row["id"]]
    return Models(models=sorted(set(ids)))


@router.get("/me/model-config", response_model=ProviderInfo | None)
def get_provider(actor: Actor, db: Db):
    return _current(db, actor.id)


@router.post("/me/model-config/models", response_model=Models)
def list_provider_models(body: ProviderInput, actor: Actor, db: Db, request: Request):
    settings = request.app.state.settings
    check_personal_endpoint(settings, body.base_url)
    secret, _ = _resolve_key(settings, db, actor.id, body.base_url, _submitted(body))
    db.rollback()  # Network calls do not hold a connection or an account lock.
    return _fetch_models(body.base_url, secret)


@router.post("/me/model-config", response_model=ProviderInfo)
def save_provider(body: SaveProvider, actor: Actor, db: Db, request: Request, key: IdempotencyKey):
    settings = request.app.state.settings
    check_personal_endpoint(settings, body.base_url)
    credential_cipher(settings)
    submitted = _submitted(body)
    tag = hmac.digest(settings.credential_key.get_secret_value().encode(), submitted.encode(), "sha256").hex() if submitted else None
    identity = SaveIdentity(base_url=body.base_url, model=body.model, credential_tag=tag)
    operation = "save_personal_model"
    record = db.get(IdempotencyRecord, (actor.id, operation, key))
    if record is not None:
        digest = content_digest({"path": request.url.path, "body": identity.model_dump(mode="json")})
        if record.digest != digest:
            raise WebError(409, "IDEMPOTENCY_CONFLICT", "同一个幂等键已用于不同的请求。")
        return record.response
    secret, reused_id = _resolve_key(settings, db, actor.id, body.base_url, submitted)
    db.rollback()
    if body.model not in _fetch_models(body.base_url, secret).models:
        raise WebError(422, "PROVIDER_MODEL_UNAVAILABLE", "所选模型不在该服务当前的模型列表。")
    db.scalar(select(User.id).where(User.id == actor.id).with_for_update())
    if session_user(db, actor.token) is None:
        raise WebError(401, "AUTH_REQUIRED", "会话已失效，请重新登录。")

    def write():
        if reused_id is not None:
            current = _current(db, actor.id)
            if current is None or current.id != reused_id:
                raise version_conflict()
        config = ModelConfigRevision(owner_id=actor.id, base_url=body.base_url, provider=PERSONAL_PROVIDER,
                                     encrypted_api_key=seal_key(settings, actor.id, body.base_url, secret),
                                     model=body.model, max_calls=1, max_output_tokens=100_000)
        db.add(config)
        db.flush()
        return ProviderInfo.model_validate(config)

    return idempotent(db, actor, operation, key, request, identity, write)
