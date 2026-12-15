"""Read-only, cross-account operations report for tasks created in a UTC time window."""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, case, func, literal, select
from sqlalchemy.exc import SQLAlchemyError

from .config import DatabaseSettings
from .database import connect
from .models import AskTurn, Message, ModelConfigRevision, PlanningCall, Run, RunEvent
from .queue_metrics import queue_report

Rate = Annotated[Decimal, Field(ge=0, max_digits=24, decimal_places=12, allow_inf_nan=False)]
RevisionKey = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,9}$")]


class Rates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_per_million: Rate
    output_per_million: Rate


class Prices(BaseModel):
    model_config = ConfigDict(extra="forbid")
    currency: Annotated[str, Field(pattern="^[A-Z]{3}$")]
    revisions: dict[RevisionKey, Rates]


def _unique_keys(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate pricing key")
        values[key] = value
    return values


def read_prices(path: Path) -> Prices:
    data = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal, object_pairs_hook=_unique_keys)
    return Prices.model_validate(data)


def _time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value)
        if parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("expected an ISO 8601 timestamp including its UTC offset") from None


def _rows(since: datetime, until: datetime):
    def ref_count(refs):
        return case((func.jsonb_typeof(refs) == "array", func.jsonb_array_length(refs))).label("ref_count")

    cfg = ModelConfigRevision
    ask = select(
        literal("ask").label("kind"), AskTurn.config_revision, cfg.provider, cfg.model, AskTurn.status,
        AskTurn.created_at, func.coalesce(AskTurn.finished_at, Message.created_at).label("finished_at"), AskTurn.error_code,
        AskTurn.dispatched_at.is_not(None).label("attempted"), AskTurn.input_tokens,
        AskTurn.output_tokens, AskTurn.total_tokens, AskTurn.prompt_revision, ref_count(AskTurn.knowledge_refs),
    ).select_from(AskTurn).join(cfg, cfg.id == AskTurn.config_revision).outerjoin(Message, and_(
        Message.conversation_id == AskTurn.conversation_id, Message.seq == AskTurn.assistant_seq,
        Message.role == "assistant",
    )).where(AskTurn.created_at >= since, AskTurn.created_at < until)

    finished = select(RunEvent.created_at).where(
        RunEvent.run_id == Run.id, RunEvent.kind == "run.finished",
    ).order_by(RunEvent.seq.desc()).limit(1).scalar_subquery()
    call = PlanningCall
    plan = select(
        literal("plan"), Run.config_revision, cfg.provider, cfg.model, Run.status, Run.created_at,
        finished, Run.error_code, call.status.in_(("SENDING", "RETURNED", "UNKNOWN")), call.input_tokens,
        call.output_tokens, call.total_tokens, call.prompt_revision, ref_count(call.knowledge_refs),
    ).select_from(Run).join(cfg, cfg.id == Run.config_revision).outerjoin(call, call.run_id == Run.id).where(
        Run.execution_mode == "planning", Run.created_at >= since, Run.created_at < until)
    return ask.union_all(plan)


TERMINALS = {"ask": {"completed", "failed"}, "plan": {"PLAN_READY", "FAILED", "CANCELLED"}}
SUCCESS = {"ask": "completed", "plan": "PLAN_READY"}
VALIDATION_ERRORS = {
    "MODEL_PLAN_STRUCTURE_INVALID": "structure",
    "MODEL_PLAN_EVIDENCE_INVALID": "evidence",
    "MODEL_PLAN_INVALID": "legacy_unclassified",
}


@dataclass
class Stats:
    statuses: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)
    usage: Counter = field(default_factory=Counter)
    priced_calls: int = 0
    unpriced_calls: int = 0
    cost: Decimal = Decimal(0)
    duration_count: int = 0
    duration_sum_us: int = 0
    duration_min_us: int | None = None
    duration_max_us: int | None = None
    reference_coverage: Counter = field(default_factory=Counter)

    def observe(self, row, rates: Rates | None) -> None:
        self.statuses[row.status] += 1
        if row.error_code in VALIDATION_ERRORS:
            self.errors[VALIDATION_ERRORS[row.error_code]] += 1
        if row.status in TERMINALS[row.kind] and row.finished_at is not None and row.finished_at >= row.created_at:
            us = (row.finished_at - row.created_at) // timedelta(microseconds=1)
            self.duration_count += 1
            self.duration_sum_us += us
            self.duration_min_us = us if self.duration_min_us is None else min(us, self.duration_min_us)
            self.duration_max_us = us if self.duration_max_us is None else max(us, self.duration_max_us)
        if not row.attempted:
            return
        self.usage["calls"] += 1
        input_count, output_count, total = row.input_tokens, row.output_tokens, row.total_tokens
        complete = input_count is not None and output_count is not None
        if input_count is not None:
            self.usage["known_input_tokens"] += input_count
        if output_count is not None:
            self.usage["known_output_tokens"] += output_count
        if total is None and complete:
            total = input_count + output_count
        if total is None:
            self.usage["unknown_total_calls"] += 1
        else:
            self.usage["known_total_tokens"] += total
        if not complete:
            self.usage["unknown_breakdown_calls"] += 1
        if rates is None:
            self.unpriced_calls += 1
        elif complete:
            self.priced_calls += 1
            self.cost += (input_count * rates.input_per_million + output_count * rates.output_per_million) / 1_000_000
        coverage = "unknown" if row.ref_count is None else ("with_references" if row.ref_count else "without_references")
        self.reference_coverage[coverage] += 1

    def summary(self, kind: str, has_prices: bool) -> dict:
        terminal = sum(self.statuses[state] for state in TERMINALS[kind])
        successes = self.statuses[SUCCESS[kind]]
        elapsed = self.duration_count
        known_cost = format(self.cost, "f") if has_prices else None
        return {
            "tasks": sum(self.statuses.values()), "statuses": dict(sorted(self.statuses.items())),
            "terminal_tasks": terminal, "successes": successes,
            "terminal_success_rate": round(successes / terminal, 6) if terminal else None,
            "validation_failures": {key: self.errors[key] for key in VALIDATION_ERRORS.values()},
            "duration_ms": {
                "observed": elapsed, "unknown_terminal": terminal - elapsed,
                "min": self.duration_min_us / 1000 if elapsed else None,
                "mean": round(self.duration_sum_us / elapsed / 1000, 3) if elapsed else None,
                "max": self.duration_max_us / 1000 if elapsed else None,
            },
            "usage": {key: self.usage[key] for key in (
                "calls", "known_input_tokens", "known_output_tokens", "known_total_tokens",
                "unknown_total_calls", "unknown_breakdown_calls",
            )},
            "estimated_cost": {
                "total": known_cost if self.priced_calls == self.usage["calls"] else None,
                "known_subtotal": known_cost, "priced_calls": self.priced_calls,
                "unpriced_calls": self.unpriced_calls,
                "missing_breakdown_calls": self.usage["unknown_breakdown_calls"],
            },
            "knowledge": {key: self.reference_coverage[key] for key in (
                "with_references", "without_references", "unknown")},
        }


def report(conn, since: datetime, until: datetime, prices: Prices | None) -> dict:
    by_kind = {kind: Stats() for kind in TERMINALS}
    by_config = defaultdict(Stats)
    by_prompt = defaultdict(Stats)
    snapshot = conn.scalar(select(func.current_timestamp()))
    with localcontext() as context:
        context.prec = 64
        with conn.execute(_rows(since, until).execution_options(yield_per=500)) as rows:
            for row in rows:
                rates = prices.revisions.get(str(row.config_revision)) if prices else None
                by_kind[row.kind].observe(row, rates)
                by_config[row.kind, row.config_revision, row.provider, row.model].observe(row, rates)
                if row.attempted:
                    by_prompt[row.kind, row.prompt_revision].observe(row, rates)
    has_prices = prices is not None
    return {
        "window": {"basis": "created_at", "since": since.isoformat(), "until": until.isoformat(),
                   "status_as_of": snapshot.astimezone(timezone.utc).isoformat()},
        "pricing_currency": prices.currency if prices else None,
        "kinds": {key: value.summary(key, has_prices) for key, value in by_kind.items()},
        "by_config": [{"kind": kind, "config_revision": revision, "provider": provider, "model": model,
                       **stats.summary(kind, has_prices)}
                      for (kind, revision, provider, model), stats in sorted(by_config.items())],
        "by_prompt": [{"kind": kind, "prompt_revision": prompt, **by_prompt[kind, prompt].summary(kind, has_prices)}
                      for kind, prompt in sorted(by_prompt, key=lambda key: (key[0], key[1] or ""))],
    }


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=_time, help="inclusive timestamp (default: 24 hours before --until)")
    parser.add_argument("--until", type=_time, help="exclusive timestamp (default: now)")
    parser.add_argument("--prices", type=Path, help="optional JSON price table keyed by immutable configuration revision")
    parser.add_argument("--queues", action="store_true", help="include current Ask/Plan backlog and claim wait P95")
    args = parser.parse_args(argv)
    until = args.until or datetime.now(timezone.utc)
    try:
        since = args.since or until - timedelta(days=1)
    except OverflowError:
        parser.error("the default time window is outside the supported range")
    if since >= until:
        parser.error("--since must precede --until")
    try:
        prices = read_prices(args.prices) if args.prices else None
    except (ValueError, OSError):
        parser.error("invalid price table: expected a currency and nonnegative per-million rates by revision")
    try:
        engine, _ = connect(DatabaseSettings())
        try:
            with engine.begin() as conn:
                conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                result = report(conn, since, until, prices)
                if args.queues:
                    result["queues"] = queue_report(conn, since, until, result["window"]["status_as_of"])
        finally:
            engine.dispose()
    except (ValidationError, SQLAlchemyError):
        parser.exit(1, "Unable to read metrics. Check database settings, read permissions, and migrations.\n")
    print(json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
