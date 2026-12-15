"""Outbox publication marker for generation jobs (align with archive)."""
from alembic import op
import sqlalchemy as sa

revision = "0020_generation_published_at"
down_revision = "0019_generation_data_size_512m"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("generation_jobs", sa.Column("published_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_generation_publish",
        "generation_jobs",
        ["available_at", "id"],
        postgresql_where=sa.text("status = 'queued' AND published_at IS NULL"),
    )


def downgrade():
    op.drop_index("ix_generation_publish", table_name="generation_jobs")
    op.drop_column("generation_jobs", "published_at")
