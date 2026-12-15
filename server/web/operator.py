"""Local operator commands; not exposed over HTTP."""
from __future__ import annotations

import argparse
import re
from getpass import getpass

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .auth import PASSWORDS
from .config import DatabaseSettings
from .database import connect
from .models import AuditLog, ModelConfigRevision, SessionRecord, User
from .schemas import AnalysisPolicy
from .security import ACCOUNT_PATTERN


def _password_hash() -> str:
    import re

    password = getpass("密码（至少 6 字符，须含字母和数字）: ")
    if not 6 <= len(password) <= 256 or not password.strip() or "\x00" in password:
        raise SystemExit("密码须为 6–256 字符，不能仅含空白或包含 NUL。")
    if re.search(r"[A-Za-z]", password) is None or re.search(r"[0-9]", password) is None:
        raise SystemExit("密码须同时包含字母和数字。")
    if password != getpass("再次输入密码: "):
        raise SystemExit("两次密码不一致。")
    return PASSWORDS.hash(password)


def main() -> None:
    parser = argparse.ArgumentParser(description="对话式造数据平台：本地运维命令")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-user")
    create.add_argument("username")
    create.add_argument("--role", choices=("user", "admin"), default="user")
    create.add_argument("--tenant", default="default", help="租户标识，已有账号升级后属于 default")
    for name in ("disable-user", "enable-user", "reset-password"):
        command = commands.add_parser(name)
        command.add_argument("username")
        command.add_argument("--reason", required=True)
    model = commands.add_parser("add-analysis-config")
    model.add_argument("--provider", required=True)
    model.add_argument("--model", required=True)
    model.add_argument("--max-calls", type=int, default=1)
    model.add_argument("--max-output-tokens", type=int, default=100_000)
    args = parser.parse_args()

    try:
        settings = DatabaseSettings()
        if args.command == "add-analysis-config":
            policy = AnalysisPolicy(provider=args.provider, model=args.model, max_calls=args.max_calls,
                                    max_output_tokens=args.max_output_tokens)
        else:
            if args.command == "create-user" and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.tenant):
                parser.error("租户标识须为 1–64 位小写字母、数字、下划线或连字符，且以字母或数字开头。")
            if not re.fullmatch(ACCOUNT_PATTERN, args.username):
                parser.error("账号须为 3–64 位字母、数字、下划线、点或连字符，且以字母或数字开头。")
            if hasattr(args, "reason") and (not 1 <= len(args.reason.strip()) <= 300 or "\x00" in args.reason):
                parser.error("请填写 1–300 字符的操作原因。")
    except ValidationError:
        parser.error("数据库配置或分析配置不符合要求。")

    password_hash = _password_hash() if args.command in {"create-user", "reset-password"} else None
    engine, sessions = connect(settings)
    try:
        with sessions.begin() as db:
            if args.command == "add-analysis-config":
                config = ModelConfigRevision(**policy.model_dump())
                db.add(config)
                db.flush()
                db.add(AuditLog(action="operator.analysis_config_created", result="success",
                                reason=f"config_revision={config.id}"))
                result = f"分析配置版本：{config.id}"
            else:
                username = args.username.lower()
                if args.command == "create-user":
                    user = User(username=username, role=args.role, password_hash=password_hash, tenant=args.tenant)
                    db.add(user)
                    db.flush()
                else:
                    user = db.scalar(select(User).where(User.username == username).with_for_update())
                    if user is None:
                        raise SystemExit("账号不存在。")
                    if args.command == "reset-password":
                        user.password_hash = password_hash
                    else:
                        user.enabled = args.command == "enable-user"
                    if args.command != "enable-user":
                        db.execute(delete(SessionRecord).where(SessionRecord.user_id == user.id))
                db.add(AuditLog(action=f"operator.{args.command}", target_id=user.id, result="success",
                                reason=getattr(args, "reason", None)))
                result = f"操作成功：{username}"
        print(result)
    except IntegrityError:
        raise SystemExit("操作冲突：账号可能已存在。") from None
    except SQLAlchemyError:
        raise SystemExit("无法完成数据库操作，请检查数据库连接和迁移版本。") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
