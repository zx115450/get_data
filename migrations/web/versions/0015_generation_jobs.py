"""Server-side sandbox generation jobs that produce downloadable data.zip."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0015_generation_jobs"
down_revision = "0014_max_output_tokens_20k"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "generation_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("plan_revision", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="queued"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.clock_timestamp()),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("request_id", sa.String(32)),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.String(512)),
        sa.Column("generator_suffix", sa.String(4), nullable=False),
        sa.Column("validator_suffix", sa.String(4), nullable=False),
        sa.Column("generator_source", sa.Text(), nullable=False),
        sa.Column("validator_source", sa.Text(), nullable=False),
        sa.Column("generator_sha256", sa.String(64), nullable=False),
        sa.Column("validator_sha256", sa.String(64), nullable=False),
        sa.Column("report", postgresql.JSONB()),
        sa.Column("data_sha256", sa.String(64)),
        sa.Column("data_size_bytes", sa.Integer()),
        sa.ForeignKeyConstraint(
            ["run_id", "plan_revision"],
            ["plan_revisions.run_id", "plan_revisions.number"],
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_generation_status",
        ),
        sa.CheckConstraint("attempt >= 1", name="ck_generation_attempt"),
        sa.CheckConstraint(
            "generator_suffix IN ('.py', '.cpp') AND validator_suffix IN ('.py', '.cpp')",
            name="ck_generation_suffix",
        ),
        sa.CheckConstraint(
            "generator_sha256 ~ '^[0-9a-f]{64}$' AND validator_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_generation_source_digest",
        ),
        sa.CheckConstraint(
            "(status <> 'succeeded') OR ("
            "report IS NOT NULL AND data_sha256 ~ '^[0-9a-f]{64}$' AND "
            "data_size_bytes BETWEEN 1 AND 67108864)",
            name="ck_generation_result",
        ),
        sa.CheckConstraint(
            "char_length(generator_source) BETWEEN 1 AND 128000 AND "
            "char_length(validator_source) BETWEEN 1 AND 128000",
            name="ck_generation_source_size",
        ),
    )
    op.create_index(
        "uq_generation_active",
        "generation_jobs",
        ["run_id", "plan_revision"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index(
        "ix_generation_dispatch",
        "generation_jobs",
        ["available_at", "id"],
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "ix_generation_history",
        "generation_jobs",
        ["run_id", "plan_revision", "created_at"],
    )


def downgrade():
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM generation_jobs) THEN
        RAISE EXCEPTION 'Generation job history prevents downgrade'; END IF; END $$""")
    op.drop_table("generation_jobs")
