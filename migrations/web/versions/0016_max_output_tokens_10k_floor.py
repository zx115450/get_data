"""Raise stored model output defaults to at least 10k tokens."""
from alembic import op

revision = "0016_max_output_tokens_10k_floor"
down_revision = "0015_generation_jobs"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "UPDATE model_config_revisions "
        "SET max_output_tokens = 10000 "
        "WHERE max_output_tokens < 10000"
    )


def downgrade():
    # Irreversible floor bump; keep values as-is.
    pass
