"""Durable, source-pinned automatic recognition jobs; calls retain existing crop ledger owners.

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = depends_on = None


def upgrade():
    from backend.app.models import RecognitionJob

    RecognitionJob.__table__.create(op.get_bind())
    protected = (
        "id",
        "tenant_id",
        "created_at",
        "document_id",
        "requested_by",
        "source_hash",
        "idempotency_key",
        "request_hash",
        "spend_cap_usd",
        "policy",
    )
    if op.get_bind().dialect.name == "postgresql":
        changed = " OR ".join(f"OLD.{f} IS DISTINCT FROM NEW.{f}" for f in protected)
        op.execute(f"""CREATE FUNCTION guard_recognition_job() RETURNS trigger AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Recognition history is immutable' USING ERRCODE='23514'; END IF;
          IF OLD.status IN ('REVIEW_REQUIRED','FAILED','CANCELLED') OR {changed}
          THEN RAISE EXCEPTION 'Recognition authorization and history are immutable'
            USING ERRCODE='23514'; END IF;
          RETURN NEW;
        END; $$ LANGUAGE plpgsql""")
        op.execute("""CREATE TRIGGER recognition_history BEFORE UPDATE OR DELETE ON recognition_jobs
                      FOR EACH ROW EXECUTE FUNCTION guard_recognition_job()""")
    else:
        changed = " OR ".join(f"OLD.{f} IS NOT NEW.{f}" for f in protected)
        op.execute(f"""CREATE TRIGGER recognition_history BEFORE UPDATE ON recognition_jobs
        WHEN OLD.status IN ('REVIEW_REQUIRED','FAILED','CANCELLED') OR {changed}
        BEGIN SELECT RAISE(ABORT, 'Recognition authorization and history are immutable'); END""")
        op.execute("""CREATE TRIGGER recognition_no_delete BEFORE DELETE ON recognition_jobs
                      BEGIN SELECT RAISE(ABORT, 'Recognition history is immutable'); END""")


def downgrade():
    op.drop_table("recognition_jobs")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION guard_recognition_job()")
