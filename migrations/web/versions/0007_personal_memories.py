"""Manually maintained, owner-private memories shared across the owner's conversations."""
from alembic import op
import sqlalchemy as sa


revision = "0007_personal_memories"
down_revision = "0006_workspace_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "personal_memories",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("category IN ('preference', 'behavior', 'knowledge')", name="ck_memory_category"),
        sa.CheckConstraint("char_length(text) BETWEEN 1 AND 2400", name="ck_memory_length"),
        sa.CheckConstraint("version >= 1", name="ck_memory_version"),
    )
    op.create_index("ix_memory_owner_order", "personal_memories", ["owner_id", "created_at", "id"])
    op.create_index("ix_memory_category_order", "personal_memories", ["owner_id", "category", "created_at", "id"])


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM personal_memories) THEN
            RAISE EXCEPTION 'Saved personal memories prevent in-place downgrade';
        END IF;
    END $$""")
    op.drop_table("personal_memories")
