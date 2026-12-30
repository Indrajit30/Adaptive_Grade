import os
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.config import get_settings
from backend.app.domain.intake import BatchCreate
from backend.app.domain.requests import AssignmentCreate
from backend.app.domain.rubric import Rubric
from backend.app.models import DocumentUpload, IntakeAttempt, IntakeJob
from backend.app.seed import COURSE_ID, seed
from backend.app.services import intake, workflow
from backend.tests.test_documents import make_pdf

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="Disposable PostgreSQL not configured"
)


def test_postgres_concurrent_claims_and_atomic_documents(tmp_path, monkeypatch, rubric_data):
    url = os.environ["TEST_DATABASE_URL"]
    config = Config("alembic.ini")
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    engine = create_engine(url)
    settings = get_settings().model_copy(update={"storage_root": tmp_path / "storage"})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    try:
        with Session(engine) as session:
            seed(session)
            assignment = workflow.create_assignment(
                session,
                actor,
                AssignmentCreate(
                    course_id=COURSE_ID,
                    title="Synthetic batch concurrency",
                    max_points="10",
                ),
            )
            assignment_id = UUID(assignment["id"])
            rubric = workflow.create_rubric(
                session, actor, assignment_id, Rubric.model_validate(rubric_data)
            )
            workflow.approve_rubric(session, actor, UUID(rubric["id"]), rubric["revision"])
            raw = make_pdf()
            batch = intake.create_batch(
                session,
                actor,
                assignment_id,
                BatchCreate(
                    rubric_version_id=rubric["id"],
                    idempotency_key=str(uuid4()),
                    files=[
                        {
                            "client_key": str(uuid4()),
                            "display_name": f"test-{i}.pdf",
                            "size_bytes": len(raw),
                        }
                        for i in range(3)
                    ],
                ),
            )
            for job in batch["jobs"]:
                intake.upload(session, actor, UUID(job["id"]), raw)
            batch_id = UUID(batch["id"])

        with ThreadPoolExecutor(max_workers=5) as pool:
            claims = list(pool.map(lambda _: intake.claim(engine, settings), range(5)))
        actual = [claim for claim in claims if claim is not None]
        assert len(actual) == 3 and len({claim[0] for claim in actual}) == 3
        with ThreadPoolExecutor(max_workers=3) as pool:
            assert all(pool.map(lambda args: intake.work(engine, settings, *args), actual))
        for claim in actual:
            assert not intake.work(engine, settings, *claim)
        with Session(engine) as session:
            result = intake.view(session, actor, intake.batch_access(session, actor, batch_id))
            assert all(job["stage"] == "REVIEW_REQUIRED" for job in result["jobs"])
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(DocumentUpload)
                    .where(DocumentUpload.assignment_id == assignment_id)
                )
                == 3
            )
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(IntakeAttempt)
                    .where(IntakeAttempt.job_id.in_([claim[0] for claim in actual]))
                )
                == 3
            )
            for statement in [
                "UPDATE intake_jobs SET content_sha256='tampered' WHERE batch_id=:batch",
                "UPDATE intake_jobs SET status='QUEUED', document_id=NULL WHERE batch_id=:batch",
                "DELETE FROM intake_batches WHERE id=:batch",
            ]:
                with pytest.raises(IntegrityError):
                    session.execute(text(statement), {"batch": batch_id})
                    session.commit()
                session.rollback()
            assert all(job["status"] == "SUCCEEDED" for job in result["jobs"])
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(IntakeJob)
                    .where(IntakeJob.batch_id == batch_id)
                )
                == 3
            )
    finally:
        engine.dispose()
