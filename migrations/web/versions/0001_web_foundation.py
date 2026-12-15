"""Initial standalone Web schema (T02–T04)."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001_web_foundation"
down_revision = None
branch_labels = None
depends_on = None


def _created():
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("username", sa.String(64), unique=True, nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.String(8), server_default="user", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _created(),
        sa.CheckConstraint("role IN ('user', 'admin')", name="ck_users_role"),
    )
    op.create_table(
        "sessions",
        sa.Column("token_digest", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _created(),
    )
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"])
    op.create_table(
        "login_buckets",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("window", sa.BigInteger(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
    )
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("target_id", sa.Uuid()),
        sa.Column("request_id", sa.String(32)),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("result", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(300)),
        _created(),
    )
    op.create_table(
        "problems",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("current_revision", sa.Integer(), nullable=False),
        _created(),
        sa.UniqueConstraint("id", "owner_id", name="uq_problems_id_owner"),
    )
    op.create_index("ix_problems_owner_id", "problems", ["owner_id"])
    op.create_table(
        "problem_revisions",
        sa.Column("problem_id", sa.Uuid(), sa.ForeignKey("problems.id"), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("materials", JSONB(), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        _created(),
    )
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        _created(),
        sa.ForeignKeyConstraint(["problem_id", "owner_id"], ["problems.id", "problems.owner_id"]),
        sa.UniqueConstraint("id", "problem_id", "owner_id", name="uq_conversations_scope"),
    )
    op.create_index("ix_conversations_owner_order", "conversations", ["owner_id", "created_at", "id"])
    op.create_table(
        "messages",
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("conversations.id"), primary_key=True),
        sa.Column("seq", sa.BigInteger(), primary_key=True),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("blocks", JSONB(), nullable=False),
        _created(),
    )
    op.create_table(
        "model_config_revisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(80), nullable=False),
        sa.Column("model", sa.String(160), nullable=False),
        sa.Column("max_calls", sa.Integer(), nullable=False),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False),
        _created(),
        sa.CheckConstraint("max_calls BETWEEN 1 AND 5", name="ck_model_config_max_calls"),
        sa.CheckConstraint("max_output_tokens BETWEEN 1 AND 16384", name="ck_model_config_max_tokens"),
    )
    op.create_table(
        "runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("input_revision", sa.Integer(), nullable=False),
        sa.Column("config_revision", sa.Integer(), sa.ForeignKey("model_config_revisions.id"), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("stage", sa.String(2), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("last_event_seq", sa.BigInteger(), nullable=False),
        _created(),
        sa.ForeignKeyConstraint(["conversation_id", "problem_id", "owner_id"],
                                ["conversations.id", "conversations.problem_id", "conversations.owner_id"]),
        sa.ForeignKeyConstraint(["problem_id", "input_revision"],
                                ["problem_revisions.problem_id", "problem_revisions.number"]),
        sa.CheckConstraint("status IN ('QUEUED', 'CANCELLED')", name="ck_runs_status"),
    )
    op.create_index("uq_runs_one_active_per_conversation", "runs", ["conversation_id"], unique=True,
                    postgresql_where=sa.text("status = 'QUEUED'"))
    op.create_index("ix_runs_conversation_order", "runs", ["conversation_id", "created_at", "id"])
    op.create_table(
        "run_events",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id"), primary_key=True),
        sa.Column("seq", sa.BigInteger(), primary_key=True),
        sa.Column("run_version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        _created(),
    )
    op.create_table(
        "idempotency_records",
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("operation", sa.String(40), primary_key=True),
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("response", JSONB()),
        _created(),
    )


def downgrade() -> None:
    for table in ("idempotency_records", "run_events", "runs", "model_config_revisions", "messages",
                  "conversations", "problem_revisions", "problems", "audit_logs", "login_buckets",
                  "sessions", "users"):
        op.drop_table(table)
