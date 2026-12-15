"""Version the user-edited context and pin the context included in an Ask request."""
from alembic import op
import sqlalchemy as sa


revision = "0006_workspace_context"
down_revision = "0005_personal_providers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_context_revisions",
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("input_revision", sa.Integer(), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id", "problem_id", "owner_id"],
                                ["conversations.id", "conversations.problem_id", "conversations.owner_id"]),
        sa.ForeignKeyConstraint(["problem_id", "input_revision"], ["problem_revisions.problem_id", "problem_revisions.number"]),
        sa.CheckConstraint("version >= 1", name="ck_workspace_context_version"),
        sa.CheckConstraint("char_length(text) <= 2400", name="ck_workspace_context_length"),
    )
    op.execute("""CREATE FUNCTION keep_workspace_context_revision() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Workspace context revisions are immutable' USING ERRCODE = '23514'; END $$""")
    op.execute("""CREATE TRIGGER workspace_context_immutable BEFORE UPDATE OR DELETE ON workspace_context_revisions
                  FOR EACH ROW EXECUTE FUNCTION keep_workspace_context_revision()""")
    op.add_column("ask_turns", sa.Column("workspace_context_version", sa.Integer()))
    op.add_column("ask_turns", sa.Column("include_history", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_foreign_key("fk_ask_workspace_context", "ask_turns", "workspace_context_revisions",
                          ["conversation_id", "input_revision", "workspace_context_version"],
                          ["conversation_id", "input_revision", "version"])


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM workspace_context_revisions)
            OR EXISTS (SELECT 1 FROM ask_turns WHERE NOT include_history) THEN
            RAISE EXCEPTION 'Saved context or Ask history preferences prevent in-place downgrade';
        END IF;
    END $$""")
    op.drop_constraint("fk_ask_workspace_context", "ask_turns", type_="foreignkey")
    op.drop_column("ask_turns", "include_history")
    op.drop_column("ask_turns", "workspace_context_version")
    op.drop_table("workspace_context_revisions")
    op.execute("DROP FUNCTION keep_workspace_context_revision()")
