"""Opt-in real data planning and one-call reservation per run."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003_real_planning"
down_revision = "0002_preview_workflow"
branch_labels = None
depends_on = None

V2_STATUSES = ("QUEUED", "RUNNING", "WAITING_USER", "PAUSING", "PAUSED", "CANCELLING", "INTERRUPTED",
               "CANCELLED", "FAILED", "PREVIEW_DONE")
V2_MODE = "(execution_mode = 'preview' AND config_revision IS NULL) OR (execution_mode = 'record_only' AND config_revision IS NOT NULL)"


def upgrade() -> None:
    op.add_column("runs", sa.Column("planning_scope", sa.String(40)))
    op.drop_constraint("ck_runs_status", "runs", type_="check")
    op.create_check_constraint("ck_runs_status", "runs", f"status IN {V2_STATUSES + ('PLAN_READY',)}")
    op.drop_constraint("ck_runs_mode", "runs", type_="check")
    op.create_check_constraint("ck_runs_mode", "runs", "(execution_mode = 'preview' AND config_revision IS NULL AND planning_scope IS NULL) OR "
                               "(execution_mode = 'record_only' AND config_revision IS NOT NULL AND planning_scope IS NULL) OR "
                               "(execution_mode = 'planning' AND config_revision IS NOT NULL AND planning_scope IS NOT NULL)")
    op.create_check_constraint("ck_planning_stage", "runs", "execution_mode <> 'planning' OR stage IN ('S1', 'S2')")
    op.create_table(
        "planning_calls",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("input_tokens", sa.BigInteger()),
        sa.Column("output_tokens", sa.BigInteger()),
        sa.Column("feedback", JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["run_id", "attempt_no"], ["stage_attempts.run_id", "stage_attempts.number"]),
        sa.CheckConstraint("status IN ('RESERVED', 'SENDING', 'RETURNED', 'UNKNOWN', 'NOT_SENT')", name="ck_planning_call_status"),
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM runs WHERE execution_mode = 'planning') THEN
            RAISE EXCEPTION 'Planning records prevent in-place downgrade';
        END IF;
    END $$""")
    op.drop_table("planning_calls")
    op.drop_constraint("ck_planning_stage", "runs", type_="check")
    op.drop_constraint("ck_runs_mode", "runs", type_="check")
    op.create_check_constraint("ck_runs_mode", "runs", V2_MODE)
    op.drop_constraint("ck_runs_status", "runs", type_="check")
    op.create_check_constraint("ck_runs_status", "runs", f"status IN {V2_STATUSES}")
    op.drop_column("runs", "planning_scope")
