"""Run the opt-in deterministic worker, separate from the HTTP app."""
from __future__ import annotations

import argparse
import time

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from .config import DatabaseSettings
from .database import connect
from .workflow.scheduler import PreviewScheduler


def main() -> None:
    parser = argparse.ArgumentParser(description="仅处理显式创建的演练运行，不调用模型或执行代码")
    parser.add_argument("--once", action="store_true", help="回收过期租约并最多处理一个阶段后退出")
    args = parser.parse_args()
    try:
        engine, sessions = connect(DatabaseSettings())
    except ValidationError:
        raise SystemExit("数据库配置不符合要求。") from None
    scheduler = PreviewScheduler(sessions)
    try:
        if args.once:
            scheduler.tick()
        else:
            while True:
                if not scheduler.tick():
                    time.sleep(1)
    except KeyboardInterrupt:
        pass
    except SQLAlchemyError:
        raise SystemExit("演练 Worker 无法访问数据库；请检查连接和迁移版本。") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
