"""Pinned grading profiles and archived paper isolation.

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014"
down_revision = "0013"
branch_labels = depends_on = None


def upgrade():
    from backend.app.models import PaperArchive

    # 0011 creates from its model on fresh installs.
    if "options" not in {
        c["name"] for c in sa.inspect(op.get_bind()).get_columns("automatic_exams")
    }:
        op.add_column(
            "automatic_exams",
            sa.Column(
                "options",
                sa.JSON().with_variant(JSONB(), "postgresql"),
                nullable=False,
                server_default="{}",
            ),
        )
    PaperArchive.__table__.create(op.get_bind())
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION guard_exam_options() RETURNS trigger AS $$
        BEGIN IF NEW.options IS DISTINCT FROM OLD.options THEN
        RAISE EXCEPTION 'Pinned grading profile is immutable' USING ERRCODE='23514'; END IF;
        RETURN NEW; END; $$ LANGUAGE plpgsql""")
        op.execute(
            "CREATE TRIGGER pinned_exam_options BEFORE UPDATE ON automatic_exams "
            "FOR EACH ROW EXECUTE FUNCTION guard_exam_options()"
        )
        op.execute(
            "CREATE TRIGGER archived_paper_immutable BEFORE UPDATE OR DELETE ON paper_archives "
            "FOR EACH ROW EXECUTE FUNCTION ag_block_history()"
        )
    else:
        op.execute(
            "CREATE TRIGGER pinned_exam_options BEFORE UPDATE ON automatic_exams "
            "WHEN NEW.options IS NOT OLD.options BEGIN SELECT RAISE(ABORT, "
            "'Pinned grading profile is immutable'); END"
        )
        for action in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER archived_paper_{action.lower()} BEFORE {action} ON paper_archives "
                "BEGIN SELECT RAISE(ABORT, 'Paper archive is immutable'); END"
            )


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER pinned_exam_options ON automatic_exams")
        op.execute("DROP FUNCTION guard_exam_options()")
    else:
        op.execute("DROP TRIGGER pinned_exam_options")
    op.drop_table("paper_archives")
    op.drop_column("automatic_exams", "options")
