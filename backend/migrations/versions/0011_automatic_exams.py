"""Source-bound automatic reading and grading orchestration.

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = depends_on = None


def upgrade():
    from backend.app.models import AutomaticExam

    AutomaticExam.__table__.create(op.get_bind())
    fields = (
        "id",
        "tenant_id",
        "created_at",
        "document_id",
        "requested_by",
        "pseudonym",
        "idempotency_key",
        "request_hash",
        "spend_cap_usd",
    )
    if op.get_bind().dialect.name == "postgresql":
        changed = " OR ".join(f"OLD.{f} IS DISTINCT FROM NEW.{f}" for f in fields)
        op.execute(f"""CREATE FUNCTION guard_automatic_exam() RETURNS trigger AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Automatic exam history is immutable' USING ERRCODE='23514'; END IF;
          IF OLD.status IN ('REVIEW_REQUIRED','READY_FOR_APPROVAL','FAILED') OR {changed}
          THEN RAISE EXCEPTION 'Automatic exam authorization and history are immutable'
            USING ERRCODE='23514'; END IF;
          RETURN NEW;
        END; $$ LANGUAGE plpgsql""")
        op.execute(
            "CREATE TRIGGER automatic_exam_history BEFORE UPDATE OR DELETE ON automatic_exams "
            "FOR EACH ROW EXECUTE FUNCTION guard_automatic_exam()"
        )
    else:
        changed = " OR ".join(f"OLD.{f} IS NOT NEW.{f}" for f in fields)
        op.execute(f"""CREATE TRIGGER automatic_exam_history BEFORE UPDATE ON automatic_exams
        WHEN OLD.status IN ('REVIEW_REQUIRED','READY_FOR_APPROVAL','FAILED') OR {changed}
        BEGIN SELECT RAISE(ABORT, 'Automatic exam authorization and history are immutable'); END""")
        op.execute(
            "CREATE TRIGGER automatic_exam_no_delete BEFORE DELETE ON automatic_exams "
            "BEGIN SELECT RAISE(ABORT, 'Automatic exam history is immutable'); END"
        )


def downgrade():
    op.drop_table("automatic_exams")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION guard_automatic_exam()")
