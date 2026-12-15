"""Raise max_output_tokens ceiling to 100k and bump stored configs."""
from alembic import op

revision = "0018_max_output_tokens_100k"
down_revision = "0017_generation_stage_jobs"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ck_model_config_max_tokens", "model_config_revisions", type_="check")
    op.create_check_constraint(
        "ck_model_config_max_tokens",
        "model_config_revisions",
        "max_output_tokens BETWEEN 1 AND 100000",
    )
    op.execute(
        "UPDATE model_config_revisions "
        "SET max_output_tokens = 100000 "
        "WHERE max_output_tokens < 100000"
    )


def downgrade():
    op.execute(
        "UPDATE model_config_revisions "
        "SET max_output_tokens = 32768 "
        "WHERE max_output_tokens > 32768"
    )
    op.drop_constraint("ck_model_config_max_tokens", "model_config_revisions", type_="check")
    op.create_check_constraint(
        "ck_model_config_max_tokens",
        "model_config_revisions",
        "max_output_tokens BETWEEN 1 AND 32768",
    )
