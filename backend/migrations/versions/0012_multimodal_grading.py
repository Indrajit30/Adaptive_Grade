"""Visual grading strategies, durable targeted runs and immutable source corrections.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = depends_on = None


def upgrade():
    from backend.app.models import SourceCorrection, SourceImage

    json_type = sa.JSON().with_variant(sa.dialects.postgresql.JSONB(), "postgresql")
    op.add_column(
        "grading_runs",
        sa.Column("grading_strategy", sa.String(40), nullable=False, server_default="text_only"),
    )
    op.add_column(
        "grading_runs", sa.Column("options", json_type, nullable=False, server_default="{}")
    )
    op.add_column("grading_runs", sa.Column("lease_token", sa.Uuid(), nullable=True))
    op.add_column(
        "grading_runs", sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True)
    )
    # 0011 originally creates from its model; fresh installs may already include this field.
    if "grading_strategy" not in {
        c["name"] for c in sa.inspect(op.get_bind()).get_columns("automatic_exams")
    }:
        op.add_column(
            "automatic_exams",
            sa.Column(
                "grading_strategy", sa.String(40), nullable=False, server_default="text_only"
            ),
        )
    SourceCorrection.__table__.create(op.get_bind())
    SourceImage.__table__.create(op.get_bind())
    run_modes(True)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION guard_visual_configuration() RETURNS trigger AS $$
        BEGIN
          IF NEW.grading_strategy IS DISTINCT FROM OLD.grading_strategy THEN
            RAISE EXCEPTION 'Grading strategy is immutable' USING ERRCODE='23514'; END IF;
          IF TG_TABLE_NAME = 'grading_runs' AND NEW.options IS DISTINCT FROM OLD.options THEN
            RAISE EXCEPTION 'Grading scope is immutable' USING ERRCODE='23514'; END IF;
          RETURN NEW;
        END; $$ LANGUAGE plpgsql""")
        for table in ("grading_runs", "automatic_exams"):
            # Separate functions avoid referencing a column absent on the other table.
            if table == "automatic_exams":
                op.execute("""CREATE FUNCTION guard_exam_strategy() RETURNS trigger AS $$
                BEGIN IF NEW.grading_strategy IS DISTINCT FROM OLD.grading_strategy THEN
                RAISE EXCEPTION 'Grading strategy is immutable' USING ERRCODE='23514'; END IF;
                RETURN NEW; END; $$ LANGUAGE plpgsql""")
            function = (
                "guard_exam_strategy"
                if table == "automatic_exams"
                else "guard_visual_configuration"
            )
            op.execute(
                f"CREATE TRIGGER visual_configuration BEFORE UPDATE ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION {function}()"
            )
        op.execute("""CREATE FUNCTION guard_source_correction() RETURNS trigger AS $$
          BEGIN RAISE EXCEPTION 'Source corrections are immutable' USING ERRCODE='23514'; END;
          $$ LANGUAGE plpgsql""")
        for table in ("source_corrections", "source_images"):
            op.execute(
                f"CREATE TRIGGER source_correction_history BEFORE UPDATE OR DELETE ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION guard_source_correction()"
            )
    else:
        for table, changed in (
            (
                "grading_runs",
                "NEW.grading_strategy IS NOT OLD.grading_strategy "
                "OR NEW.options IS NOT OLD.options",
            ),
            ("automatic_exams", "NEW.grading_strategy IS NOT OLD.grading_strategy"),
        ):
            op.execute(
                f"CREATE TRIGGER visual_configuration_{table} BEFORE UPDATE ON {table} "
                f"WHEN {changed} BEGIN "
                "SELECT RAISE(ABORT, 'Grading configuration is immutable'); END"
            )
        for table in ("source_corrections", "source_images"):
            for action in ("UPDATE", "DELETE"):
                op.execute(
                    f"CREATE TRIGGER source_correction_{table}_{action.lower()} "
                    f"BEFORE {action} ON {table} BEGIN "
                    "SELECT RAISE(ABORT, 'Source history is immutable'); END"
                )


def downgrade():
    run_modes(False)
    op.drop_table("source_corrections")
    op.drop_table("source_images")
    for table in ("grading_runs", "automatic_exams"):
        op.execute(
            f"DROP TRIGGER visual_configuration ON {table}"
            if op.get_bind().dialect.name == "postgresql"
            else f"DROP TRIGGER visual_configuration_{table}"
        )
    if op.get_bind().dialect.name == "postgresql":
        for name in (
            "guard_source_correction",
            "guard_visual_configuration",
            "guard_exam_strategy",
        ):
            op.execute(f"DROP FUNCTION {name}()")
    op.drop_column("automatic_exams", "grading_strategy")
    for name in ("lease_until", "lease_token", "options", "grading_strategy"):
        op.drop_column("grading_runs", name)


def run_modes(visual):
    allowed = (
        "'synchronous','background','visual_background'" if visual else "'synchronous','background'"
    )
    invalid = (
        f"NEW.execution_mode NOT IN ({allowed}) OR NEW.revision < 1 OR "
        + "(NEW.execution_mode = 'background' AND NEW.provider <> 'fake')"
    )
    if visual:
        invalid += (
            " OR (NEW.execution_mode = 'visual_background' AND "
            "(NEW.provider <> 'openai' OR NEW.grading_strategy NOT IN "
            "('direct_visual','ocr_assisted_visual')))"
        )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"""CREATE OR REPLACE FUNCTION ag_queue_run_mode()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF {invalid} THEN RAISE EXCEPTION 'Invalid grading mode' USING ERRCODE='23514';
        END IF; RETURN NEW; END; $$""")
    else:
        for event in ("INSERT", "UPDATE"):
            op.execute(f"DROP TRIGGER ag_queue_run_mode_{event.lower()}")
            op.execute(
                f"CREATE TRIGGER ag_queue_run_mode_{event.lower()} BEFORE {event} "
                f"ON grading_runs WHEN {invalid} BEGIN "
                "SELECT RAISE(ABORT, 'Invalid grading mode'); END"
            )
