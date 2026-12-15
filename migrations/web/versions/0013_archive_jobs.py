"""Durable archive requests and their RabbitMQ publication state."""
from alembic import op
import sqlalchemy as sa

revision = "0013_archive_jobs"
down_revision = "0012_run_ask_sources"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "archive_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("plan_revision", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="queued"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("request_id", sa.String(32)),
        sa.Column("error_code", sa.String(64)),
        sa.ForeignKeyConstraint(["run_id", "plan_revision"], ["plan_revisions.run_id", "plan_revisions.number"]),
        sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name="ck_archive_status"),
        sa.CheckConstraint("attempt >= 1", name="ck_archive_attempt"),
    )
    op.create_index("uq_archive_active", "archive_jobs", ["run_id", "plan_revision"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.create_index("ix_archive_dispatch", "archive_jobs", ["available_at", "id"],
                    postgresql_where=sa.text("status = 'queued' AND published_at IS NULL"))
    op.create_index("ix_archive_history", "archive_jobs", ["run_id", "plan_revision", "created_at"])


def downgrade():
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM archive_jobs) THEN
        RAISE EXCEPTION 'Archive job history prevents downgrade'; END IF; END $$""")
    op.drop_table("archive_jobs")
