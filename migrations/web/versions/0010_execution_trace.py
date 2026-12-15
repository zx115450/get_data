"""Correlate HTTP and worker activity with durable task records."""
from alembic import op
import sqlalchemy as sa

revision = "0010_execution_trace"
down_revision = "0009_public_guide_versions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("run_events", sa.Column("request_id", sa.String(32)))
    op.add_column("planning_calls", sa.Column("dispatched_at", sa.DateTime(timezone=True)))
    op.add_column("ask_turns", sa.Column("request_id", sa.String(32)))
    op.add_column("ask_turns", sa.Column("claimed_at", sa.DateTime(timezone=True)))
    op.add_column("ask_turns", sa.Column("finished_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("ask_turns", "finished_at")
    op.drop_column("ask_turns", "claimed_at")
    op.drop_column("ask_turns", "request_id")
    op.drop_column("planning_calls", "dispatched_at")
    op.drop_column("run_events", "request_id")
