"""Allow stage-only generation jobs (generator/validator) without data.zip."""
from alembic import op

revision = "0017_generation_stage_jobs"
down_revision = "0016_max_output_tokens_10k_floor"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ck_generation_result", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_result",
        "generation_jobs",
        "(status <> 'succeeded') OR ("
        "report IS NOT NULL AND ("
        "(data_sha256 ~ '^[0-9a-f]{64}$' AND data_size_bytes BETWEEN 1 AND 67108864) OR "
        "(report ? 'entry' AND report->>'entry' IN ('generator', 'validator'))"
        "))",
    )


def downgrade():
    op.drop_constraint("ck_generation_result", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_result",
        "generation_jobs",
        "(status <> 'succeeded') OR ("
        "report IS NOT NULL AND data_sha256 ~ '^[0-9a-f]{64}$' AND "
        "data_size_bytes BETWEEN 1 AND 67108864)",
    )
