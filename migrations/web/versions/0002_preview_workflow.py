"""Durable decisions, attempts, checkpoints, and preview runs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002_preview_workflow"
down_revision = "0001_web_foundation"
branch_labels = None
depends_on = None

ACTIVE = ("QUEUED", "RUNNING", "WAITING_USER", "PAUSING", "PAUSED", "CANCELLING", "INTERRUPTED")
TERMINAL = ("CANCELLED", "FAILED", "PREVIEW_DONE")
STAGES = ("S1", "S2", "S4", "S5", "S6")


def _created():
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.add_column("runs", sa.Column("execution_mode", sa.String(16), server_default="record_only", nullable=False))
    op.add_column("runs", sa.Column("attempt_no", sa.Integer(), server_default="0", nullable=False))
    op.add_column("runs", sa.Column("resume_status", sa.String(24)))
    op.add_column("runs", sa.Column("plan_revision", sa.Integer()))
    op.add_column("runs", sa.Column("error_code", sa.String(40)))
    op.alter_column("runs", "config_revision", existing_type=sa.Integer(), nullable=True)
    op.drop_constraint("ck_runs_status", "runs", type_="check")
    op.create_check_constraint("ck_runs_status", "runs", f"status IN {ACTIVE + TERMINAL}")
    op.create_check_constraint("ck_runs_stage", "runs", f"stage IN {STAGES}")
    op.create_check_constraint("ck_runs_mode", "runs", "(execution_mode = 'preview' AND config_revision IS NULL) OR "
                               "(execution_mode = 'record_only' AND config_revision IS NOT NULL)")
    op.drop_index("uq_runs_one_active_per_conversation", table_name="runs")
    op.create_index("uq_runs_one_active_per_conversation", "runs", ["conversation_id"], unique=True,
                    postgresql_where=sa.text(f"status IN {ACTIVE}"))
    op.create_index("ix_runs_preview_queue", "runs", ["created_at", "id"],
                    postgresql_where=sa.text("execution_mode = 'preview' AND status = 'QUEUED'"))
    op.create_table(
        "stage_attempts",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id"), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("stage", sa.String(2), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("dependency_digest", sa.String(64), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(40)),
        _created(),
    )
    op.create_index("ix_stage_attempts_run_stage", "stage_attempts", ["run_id", "stage"])
    op.create_table(
        "checkpoints",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("stage", sa.String(2), primary_key=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("dependency_digest", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("output", JSONB(), nullable=False),
        _created(),
        sa.ForeignKeyConstraint(["run_id", "attempt_no"], ["stage_attempts.run_id", "stage_attempts.number"]),
    )
    op.create_table(
        "plan_revisions",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id"), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("plan", JSONB(), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("reason", sa.Text()),
        _created(),
    )
    op.create_table(
        "decisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("stage", sa.String(2), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("input_revision", sa.Integer(), nullable=False),
        sa.Column("plan_revision", sa.Integer()),
        sa.Column("config_revision", sa.Integer()),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("card", JSONB(), nullable=False),
        sa.Column("response", JSONB()),
        sa.Column("answered_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        _created(),
    )
    op.create_index("uq_decisions_one_pending", "decisions", ["run_id"], unique=True,
                    postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index("ix_decisions_run_order", "decisions", ["run_id", "created_at", "id"])


def downgrade() -> None:
    # Never silently delete preview results or downgrade an incompatible active run.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM runs WHERE execution_mode <> 'record_only'
                   OR status NOT IN ('QUEUED', 'CANCELLED')) THEN
            RAISE EXCEPTION 'Web workflow downgrade requires a compatible, disposable database';
        END IF;
    END $$""")
    for table in ("decisions", "plan_revisions", "checkpoints", "stage_attempts"):
        op.drop_table(table)
    op.drop_index("ix_runs_preview_queue", table_name="runs")
    op.drop_index("uq_runs_one_active_per_conversation", table_name="runs")
    op.create_index("uq_runs_one_active_per_conversation", "runs", ["conversation_id"], unique=True,
                    postgresql_where=sa.text("status = 'QUEUED'"))
    for constraint in ("ck_runs_stage", "ck_runs_mode", "ck_runs_status"):
        op.drop_constraint(constraint, "runs", type_="check")
    op.create_check_constraint("ck_runs_status", "runs", "status IN ('QUEUED', 'CANCELLED')")
    op.alter_column("runs", "config_revision", existing_type=sa.Integer(), nullable=False)
    for column in ("execution_mode", "attempt_no", "resume_status", "plan_revision", "error_code"):
        op.drop_column("runs", column)
