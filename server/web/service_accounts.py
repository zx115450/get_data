"""Tenant-scoped, read-only metering credentials, issued by the local operator."""
import argparse
import hashlib
import re
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Request
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from .config import DatabaseSettings
from .database import connect
from .http import Db, WebError
from .models import AuditLog, ServiceAccount, User
from .security import new_token, valid_token
from .usage import Usage, _counts, _usage_rows

router = APIRouter(tags=["service accounts"])


def _digest(secret: str) -> str:
    return hashlib.sha256(("service:" + secret).encode("ascii")).hexdigest()


def issue(db, tenant: str, name: str, days: int) -> tuple[UUID, str]:
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value) for value in (tenant, name)) or not 1 <= days <= 90:
        raise ValueError("请使用合法的租户和服务标识，有效期为 1–90 天。")
    if db.scalar(select(User.id).where(User.tenant == tenant).limit(1)) is None:
        raise ValueError("租户尚无账号。")
    secret = "gds_" + new_token()
    identity = ServiceAccount(tenant=tenant, name=name, token_digest=_digest(secret),
                              expires_at=db.scalar(select(func.now())) + timedelta(days=days))
    db.add(identity)
    db.flush()
    db.add(AuditLog(action="service.issue", target_id=identity.id, result="success"))
    return identity.id, secret


def revoke(db, identity_id: UUID):
    identity = db.get(ServiceAccount, identity_id, with_for_update=True)
    if identity is None:
        raise ValueError("服务账号不存在。")
    if not identity.revoked:
        identity.revoked = True
        db.add(AuditLog(action="service.revoke", target_id=identity.id, result="success"))


@router.get("/service/usage", response_model=Usage)
def service_usage(request: Request, db: Db):
    values = request.headers.getlist("authorization")
    scheme, _, secret = values[0].partition(" ") if len(values) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not secret.startswith("gds_") or not valid_token(secret[4:]):
        raise WebError(401, "SERVICE_AUTH_REQUIRED", "需要有效的服务凭证。")
    identity = db.scalar(select(ServiceAccount).where(ServiceAccount.token_digest == _digest(secret),
                         ServiceAccount.revoked.is_(False), ServiceAccount.expires_at > func.now()).with_for_update(read=True))
    if identity is None:
        raise WebError(401, "SERVICE_AUTH_REQUIRED", "需要有效的服务凭证。")
    calls = _usage_rows(select(User.id).where(User.tenant == identity.tenant))
    result = db.execute(select(*_counts(calls.c)).select_from(calls)).mappings().one()
    db.add(AuditLog(action="service.read_usage", target_id=identity.id, result="success", request_id=request.state.request_id))
    db.commit()
    return Usage.model_validate(result)


def main():
    parser = argparse.ArgumentParser(description="管理仅可读取所属租户汇总模型用量的服务账号")
    commands = parser.add_subparsers(dest="action", required=True)
    make = commands.add_parser("issue")
    make.add_argument("--tenant", required=True)
    make.add_argument("--name", required=True)
    make.add_argument("--days", type=int, default=30)
    commands.add_parser("revoke").add_argument("id", type=UUID)
    args = parser.parse_args()
    engine, sessions = connect(DatabaseSettings())
    try:
        with sessions.begin() as db:
            if args.action == "issue":
                identity_id, token = issue(db, args.tenant, args.name, args.days)
            else:
                revoke(db, args.id)
        if args.action == "issue":
            print(f"服务账号 {identity_id}\n{token}")
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except SQLAlchemyError:
        parser.exit(1, "服务账号操作未完成，请检查数据库与迁移版本。\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
