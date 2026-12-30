import os
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import demo
from backend.app.api.dependencies import Actor
from backend.app.config import get_settings
from backend.app.models import DocumentUpload
from backend.app.services import workflow


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="Disposable PostgreSQL not configured"
)
@pytest.mark.parametrize("pdf", [False, True])
def test_postgres_demo_and_database_guards(tmp_path, monkeypatch, pdf):
    url = os.environ["TEST_DATABASE_URL"]
    config = Config("alembic.ini")
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    engine = create_engine(url)
    settings = get_settings().model_copy(update={"storage_root": tmp_path / "storage"})
    monkeypatch.setattr(demo, "get_engine", lambda: engine)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    try:
        result = demo.run_demo(tmp_path / "approved.csv", pdf=pdf)
        assert result["approved_total"] == "9.00"
        assert result["actual_api_cost_usd"] == "0.00"
        assert ",9.00,10.00,APPROVED" in (tmp_path / "approved.csv").read_text()
        with Session(engine) as session:
            if pdf:
                actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
                grades = workflow.grades_view(session, actor, UUID(result["submission_id"]))
                assert grades["questions"][1]["criteria"][0]["evidence"][0]["page"] == 2
                document = session.scalar(select(DocumentUpload))
                assert document.state == "CONFIRMED"
                with pytest.raises(IntegrityError):
                    session.execute(text("UPDATE document_uploads SET extraction = '{}'"))
                session.rollback()
            for statement in [
                "UPDATE grading_attempts SET model = 'changed'",
                "DELETE FROM audit_events",
                "DELETE FROM grade_decisions",
                "UPDATE rubric_versions SET content_hash = 'changed'",
                "UPDATE criteria SET max_points = 100",
            ]:
                with pytest.raises(IntegrityError):
                    session.execute(text(statement))
                session.rollback()
    finally:
        engine.dispose()
