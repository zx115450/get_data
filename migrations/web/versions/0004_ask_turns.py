"""Durable, revision-scoped Ask turns and live response text."""
from alembic import op
import sqlalchemy as sa


revision = "0004_ask_turns"
down_revision = "0003_real_planning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ask_turns",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("input_revision", sa.Integer(), nullable=False),
        sa.Column("config_revision", sa.Integer(), sa.ForeignKey("model_config_revisions.id"), nullable=False),
        sa.Column("user_seq", sa.BigInteger(), nullable=False),
        sa.Column("assistant_seq", sa.BigInteger()),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("draft_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("deadline", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(40)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id", "problem_id", "owner_id"],
                                ["conversations.id", "conversations.problem_id", "conversations.owner_id"]),
        sa.ForeignKeyConstraint(["problem_id", "input_revision"], ["problem_revisions.problem_id", "problem_revisions.number"]),
        sa.ForeignKeyConstraint(["conversation_id", "user_seq"], ["messages.conversation_id", "messages.seq"]),
        sa.ForeignKeyConstraint(["conversation_id", "assistant_seq"], ["messages.conversation_id", "messages.seq"]),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="ck_ask_status"),
    )
    op.create_index("uq_ask_active", "ask_turns", ["conversation_id"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.create_index("ix_ask_history", "ask_turns", ["conversation_id", "user_seq"])
    op.create_index("ix_ask_queue", "ask_turns", ["created_at", "id"], postgresql_where=sa.text("status = 'queued'"))


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM ask_turns) THEN
            RAISE EXCEPTION 'Ask history prevents in-place downgrade';
        END IF;
    END $$""")
    op.drop_table("ask_turns")
