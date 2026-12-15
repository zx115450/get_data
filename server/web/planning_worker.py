"""Explicit worker entry point for OpenAI-backed planning; never executes problem code."""
from __future__ import annotations

import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Literal

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from .ask_worker import AskWorker
from .config import DatabaseSettings
from .database import connect
from .workflow.scheduler import PlanningScheduler


def serve_queues(plan_tick: Callable[[], bool], ask_tick: Callable[[], bool], stopping: Event, *,
                 queue: Literal["both", "ask", "plan"] = "both", once: bool = False) -> None:
    ticks = {"both": (plan_tick, ask_tick), "ask": (ask_tick,), "plan": (plan_tick,)}[queue]
    if once:
        for tick in ticks:
            if tick():
                break
        return

    def consume(tick: Callable[[], bool]) -> None:
        try:
            while not stopping.is_set():
                if not tick():
                    stopping.wait(1)
        finally:
            stopping.set()

    if len(ticks) == 1:
        consume(ticks[0])
        return
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="planning") as pool:
        planner = pool.submit(consume, plan_tick)
        consume(ask_tick)
        planner.result()


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="处理已明确授权的方案规划和 Ask 对话，不执行代码")
    parser.add_argument("--once", action="store_true", help="回收过期租约并最多处理一个阶段后退出")
    parser.add_argument("--queue", choices=("both", "ask", "plan"), default="both",
                        help="消费指定队列，可分别扩容 Ask 和正式 Plan（默认 both）")
    args = parser.parse_args(argv)
    try:
        settings = DatabaseSettings()
        engine, sessions = connect(settings)
    except ValidationError:
        raise SystemExit("数据库配置不符合要求。") from None
    try:
        scheduler = PlanningScheduler(sessions, settings=settings)
        ask = AskWorker(sessions, settings=settings)
        serve_queues(scheduler.tick, ask.tick, Event(), queue=args.queue, once=args.once)
    except KeyboardInterrupt:
        pass
    except SQLAlchemyError:
        raise SystemExit("规划 Worker 无法访问数据库；请检查连接和迁移版本。") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
