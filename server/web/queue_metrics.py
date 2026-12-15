"""Aggregate the current backlog and wait before each recorded Ask or Plan claim."""
from datetime import datetime

from sqlalchemy import Connection, text


def queue_report(conn: Connection, since: datetime, until: datetime, snapshot_at: str) -> dict:
    # A Plan can enter QUEUED repeatedly. Pair each claim with its immediately
    # preceding state transition, skipping drafts, decision receipts and other events.
    rows = conn.execute(text("""
        WITH plan_marks AS (
            SELECT e.run_id, e.seq - 1 AS preceding_seq, e.created_at AS end_at, false AS waiting
            FROM run_events e JOIN runs r ON r.id = e.run_id
            WHERE r.execution_mode = 'planning' AND e.kind = 'run.state_changed'
              AND e.created_at >= :since AND e.created_at < :until AND e.payload->>'status' = 'RUNNING'
            UNION ALL
            SELECT r.id, r.last_event_seq, CURRENT_TIMESTAMP, true
            FROM runs r WHERE r.execution_mode = 'planning' AND r.status = 'QUEUED'
        ), periods AS (
            SELECT 'ask' AS lane, true AS waiting, created_at AS queued_at, CURRENT_TIMESTAMP AS end_at
            FROM ask_turns WHERE status = 'queued'
            UNION ALL
            SELECT 'ask', false, created_at, claimed_at FROM ask_turns
            WHERE claimed_at >= :since AND claimed_at < :until
            UNION ALL
            SELECT 'plan', m.waiting, CASE WHEN prev.state = 'QUEUED' THEN prev.created_at END, m.end_at
            FROM plan_marks m LEFT JOIN LATERAL (
                SELECT e.payload->>'status' AS state, e.created_at
                FROM run_events e WHERE e.run_id = m.run_id AND e.seq <= m.preceding_seq
                  AND e.kind IN ('run.state_changed', 'run.finished')
                ORDER BY e.seq DESC LIMIT 1
            ) prev ON true
        ), samples AS (
            SELECT lane, waiting, CASE WHEN end_at >= queued_at
                   THEN EXTRACT(EPOCH FROM (end_at - queued_at))::double precision * 1000 END AS ms
            FROM periods
        )
        SELECT lanes.lane, count(*) FILTER (WHERE waiting) AS queued,
               max(ms) FILTER (WHERE waiting) AS oldest_ms,
               count(*) FILTER (WHERE waiting AND ms IS NULL) AS unknown_age,
               count(ms) FILTER (WHERE NOT waiting) AS measured,
               count(*) FILTER (WHERE NOT waiting AND ms IS NULL) AS unknown_wait,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY ms) FILTER (WHERE NOT waiting) AS p95_ms
        FROM (VALUES ('ask'), ('plan')) AS lanes(lane) LEFT JOIN samples USING (lane)
        GROUP BY lanes.lane ORDER BY lanes.lane
    """), {"since": since, "until": until}).mappings()
    return {
        "backlog_as_of": snapshot_at,
        "claim_window": {"since": since.isoformat(), "until": until.isoformat()},
        "by_queue": {
            row.lane: {
                "queued": row.queued,
                "oldest_known_age_ms": row.oldest_ms,
                "unknown_age": row.unknown_age,
                "claim_wait_ms": {"observed": row.measured, "unknown": row.unknown_wait, "p95": row.p95_ms},
            }
            for row in rows
        },
    }
