"""Keep each explicitly adopted Ask as an immutable link to a separate Plan."""
from alembic import op
import sqlalchemy as sa

revision = "0012_run_ask_sources"
down_revision = "0011_run_artifacts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "run_ask_sources",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id"), primary_key=True),
        sa.Column("turn_id", sa.Uuid(), sa.ForeignKey("ask_turns.id"), nullable=False),
    )
    op.execute("""CREATE FUNCTION check_run_ask_source() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'Plan Ask sources are immutable' USING ERRCODE = '23514';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM runs r JOIN ask_turns a ON a.id = NEW.turn_id
                JOIN messages m ON m.conversation_id = a.conversation_id AND m.seq = a.assistant_seq
                WHERE r.id = NEW.run_id AND r.execution_mode = 'planning' AND a.status = 'completed'
                    AND m.role = 'assistant' AND r.owner_id = a.owner_id AND r.conversation_id = a.conversation_id
                    AND r.problem_id = a.problem_id AND r.input_revision = a.input_revision
            ) THEN
                RAISE EXCEPTION 'Ask source is outside the completed Plan context' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER run_ask_sources_valid BEFORE INSERT OR UPDATE OR DELETE ON run_ask_sources
                  FOR EACH ROW EXECUTE FUNCTION check_run_ask_source()""")


def downgrade():
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM run_ask_sources) THEN
        RAISE EXCEPTION 'Linked Ask sources prevent downgrade'; END IF; END $$""")
    op.drop_table("run_ask_sources")
    op.execute("DROP FUNCTION check_run_ask_source()")
