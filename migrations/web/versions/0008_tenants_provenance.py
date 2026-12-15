"""Tenant-bound monitoring identities and the provenance of dispatched model requests."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008_tenants_provenance"
down_revision = "0007_personal_memories"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("tenant", sa.String(64), nullable=False, server_default="default"))
    op.create_index("ix_users_tenant", "users", ["tenant"])
    op.create_table("service_accounts",
                    sa.Column("id", sa.Uuid(), primary_key=True),
                    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
                    sa.Column("tenant", sa.String(64), nullable=False),
                    sa.Column("name", sa.String(64), nullable=False),
                    sa.Column("token_digest", sa.String(64), unique=True, nullable=False),
                    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()))
    for table in ("ask_turns", "planning_calls"):
        op.add_column(table, sa.Column("prompt_revision", sa.String(64)))
        op.add_column(table, sa.Column("knowledge_refs", JSONB))


def downgrade():
    # Dropping tenant membership on a populated multi-tenant installation would expand admin access.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM users WHERE tenant <> 'default') OR EXISTS (SELECT 1 FROM service_accounts)
           OR EXISTS (SELECT 1 FROM ask_turns WHERE prompt_revision IS NOT NULL OR knowledge_refs <> 'null'::jsonb)
           OR EXISTS (SELECT 1 FROM planning_calls WHERE prompt_revision IS NOT NULL OR knowledge_refs <> 'null'::jsonb)
        THEN RAISE EXCEPTION 'Tenant, service identity or model provenance data prevents downgrade'; END IF;
    END $$""")
    for table in ("ask_turns", "planning_calls"):
        op.drop_column(table, "knowledge_refs")
        op.drop_column(table, "prompt_revision")
    op.drop_table("service_accounts")
    op.drop_index("ix_users_tenant", table_name="users")
    op.drop_column("users", "tenant")
