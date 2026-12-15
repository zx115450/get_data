"""Pin the bytes of each approved export on first materialization."""
from alembic import op
import sqlalchemy as sa

revision = "0011_run_artifacts"
down_revision = "0010_execution_trace"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "run_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("plan_revision", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("backend", sa.String(8), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("payload", sa.LargeBinary()),
        sa.Column("request_id", sa.String(32)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.ForeignKeyConstraint(["run_id", "plan_revision"], ["plan_revisions.run_id", "plan_revisions.number"]),
        sa.UniqueConstraint("run_id", "plan_revision", "kind", name="uq_run_artifact"),
        sa.CheckConstraint("kind IN ('range.json', 'generation-kit.zip')", name="ck_artifact_kind"),
        sa.CheckConstraint("size_bytes BETWEEN 0 AND 4194304 AND sha256 ~ '^[0-9a-f]{64}$'",
                           name="ck_artifact_digest"),
        sa.CheckConstraint("(backend = 'minio' AND payload IS NULL) OR "
                           "(backend = 'postgres' AND payload IS NOT NULL AND octet_length(payload) = size_bytes "
                           "AND sha256 = encode(sha256(payload), 'hex'))", name="ck_artifact_storage"),
    )
    op.execute("""CREATE FUNCTION keep_run_artifact() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Run artifacts are immutable' USING ERRCODE = '23514'; END $$""")
    op.execute("""CREATE TRIGGER run_artifacts_immutable BEFORE UPDATE OR DELETE ON run_artifacts
                  FOR EACH ROW EXECUTE FUNCTION keep_run_artifact()""")


def downgrade():
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM run_artifacts) THEN
        RAISE EXCEPTION 'Archived run artifacts prevent downgrade'; END IF; END $$""")
    op.drop_table("run_artifacts")
    op.execute("DROP FUNCTION keep_run_artifact()")
