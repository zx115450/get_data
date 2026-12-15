"""Raise model output token ceiling and default personal Ask/Plan to 20k."""
from alembic import op

revision = "0014_max_output_tokens_20k"
down_revision = "0013_archive_jobs"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ck_model_config_max_tokens", "model_config_revisions", type_="check")
    op.create_check_constraint(
        "ck_model_config_max_tokens",
        "model_config_revisions",
        "max_output_tokens BETWEEN 1 AND 32768",
    )
    op.execute("UPDATE model_config_revisions SET max_output_tokens = 20000 WHERE max_output_tokens = 4096")


def downgrade():
    op.execute(
        "UPDATE model_config_revisions SET max_output_tokens = 4096 "
        "WHERE max_output_tokens > 16384"
    )
    op.drop_constraint("ck_model_config_max_tokens", "model_config_revisions", type_="check")
    op.create_check_constraint(
        "ck_model_config_max_tokens",
        "model_config_revisions",
        "max_output_tokens BETWEEN 1 AND 16384",
    )
