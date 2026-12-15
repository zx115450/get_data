"""Owner-scoped provider revisions and observed token usage."""
from alembic import op
import sqlalchemy as sa


revision = "0005_personal_providers"
down_revision = "0004_ask_turns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_config_revisions", sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id")))
    op.add_column("model_config_revisions", sa.Column("base_url", sa.String(512)))
    op.add_column("model_config_revisions", sa.Column("encrypted_api_key", sa.Text()))
    op.create_check_constraint("ck_model_config_credentials", "model_config_revisions",
                               "(owner_id IS NULL AND base_url IS NULL AND encrypted_api_key IS NULL) OR "
                               "(owner_id IS NOT NULL AND provider = 'openai-compatible' "
                               "AND base_url IS NOT NULL AND encrypted_api_key IS NOT NULL)")
    op.create_index("ix_model_config_owner_revision", "model_config_revisions", ["owner_id", "id"])
    op.add_column("ask_turns", sa.Column("dispatched_at", sa.DateTime(timezone=True)))
    for field in ("input_tokens", "output_tokens", "total_tokens"):
        op.add_column("ask_turns", sa.Column(field, sa.BigInteger()))
    op.add_column("planning_calls", sa.Column("total_tokens", sa.BigInteger()))
    op.execute("UPDATE ask_turns SET dispatched_at = created_at WHERE status = 'completed'")
    op.create_index("ix_ask_usage_owner", "ask_turns", ["owner_id"],
                    postgresql_where=sa.text("dispatched_at IS NOT NULL"))
    op.create_index("ix_planning_usage_owner", "runs", ["owner_id"],
                    postgresql_where=sa.text("execution_mode = 'planning'"))


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM model_config_revisions WHERE owner_id IS NOT NULL) THEN
            RAISE EXCEPTION 'Personal provider revisions prevent in-place downgrade';
        END IF;
        IF EXISTS (SELECT 1 FROM ask_turns WHERE input_tokens IS NOT NULL OR output_tokens IS NOT NULL
                   OR total_tokens IS NOT NULL OR (dispatched_at IS NOT NULL AND status <> 'completed'))
            OR EXISTS (SELECT 1 FROM planning_calls WHERE total_tokens IS NOT NULL) THEN
            RAISE EXCEPTION 'Observed model usage prevents in-place downgrade';
        END IF;
    END $$""")
    op.drop_index("ix_planning_usage_owner", table_name="runs")
    op.drop_index("ix_ask_usage_owner", table_name="ask_turns")
    op.drop_column("planning_calls", "total_tokens")
    for field in ("total_tokens", "output_tokens", "input_tokens", "dispatched_at"):
        op.drop_column("ask_turns", field)
    op.drop_index("ix_model_config_owner_revision", table_name="model_config_revisions")
    op.drop_constraint("ck_model_config_credentials", "model_config_revisions")
    for field in ("encrypted_api_key", "base_url", "owner_id"):
        op.drop_column("model_config_revisions", field)
