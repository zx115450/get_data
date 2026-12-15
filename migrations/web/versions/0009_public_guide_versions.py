"""Retain public guide documents cited at dispatch and the digest of each authorized Ask."""
from alembic import op
import sqlalchemy as sa

revision = "0009_public_guide_versions"
down_revision = "0008_tenants_provenance"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("ask_turns", sa.Column("authorized_input_digest", sa.String(64)))
    op.create_table(
        "public_guide_versions",
        sa.Column("source", sa.String(64), primary_key=True),
        sa.Column("revision", sa.String(64), primary_key=True),
        sa.Column("document", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("revision = encode(sha256(convert_to(document, 'UTF8')), 'hex')",
                           name="ck_public_guide_content_digest"),
    )


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM public_guide_versions)
           OR EXISTS (SELECT 1 FROM ask_turns WHERE status IN ('queued', 'running')
                      AND dispatched_at IS NULL AND authorized_input_digest IS NOT NULL)
        THEN RAISE EXCEPTION 'Archived guides or pending Ask authorizations prevent downgrade'; END IF;
    END $$""")
    op.drop_table("public_guide_versions")
    op.drop_column("ask_turns", "authorized_input_digest")
