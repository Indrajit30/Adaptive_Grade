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
from backend.app.domain.requests import AssignmentCreate, RunCreate, SubmissionCreate
from backend.app.domain.rubric import Rubric
from backend.app.models import Attempt, GradingJob
from backend.app.seed import COURSE_ID, seed
from backend.app.services import grading_queue as queue
from backend.app.services import workflow

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="Disposable PostgreSQL not configured"
)


def test_postgres_claims_and_duplicate_publication_are_atomic(tmp_path, monkeypatch, rubric_data):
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
                    course_id=COURSE_ID, title="Synthetic background grading", max_points="10"
                ),
            )
            assignment_id = UUID(assignment["id"])
            rubric = workflow.create_rubric(
                session, actor, assignment_id, Rubric.model_validate(rubric_data)
            )
            workflow.approve_rubric(session, actor, UUID(rubric["id"]), rubric["revision"])
            ids = []
            for index in range(3):
                paper = workflow.add_submission(
                    session,
                    actor,
                    assignment_id,
                    SubmissionCreate(
                        pseudonym=f"paper-{index}",
                        idempotency_key=str(uuid4()),
                        answers=[
                            {"question_id": "Q1", "status": "answered", "text": "B"},
                            {"question_id": "Q2", "status": "answered", "text": "2.18"},
                            {"question_id": "Q3", "status": "ambiguous", "text": "unclear"},
                        ],
                    ),
                )
                ids.append(paper["id"])
            run = workflow.create_run(
                session,
                actor,
                assignment_id,
                RunCreate(
                    rubric_version_id=rubric["id"],
                    submission_ids=ids,
                    idempotency_key=str(uuid4()),
                    execution_mode="background",
                ),
            )
            run_id = UUID(run["id"])
        with ThreadPoolExecutor(max_workers=5) as pool:
            claims = [c for c in pool.map(lambda _: queue.claim(engine, settings), range(5)) if c]
        assert len(claims) == 3 and len({c[0] for c in claims}) == 3
        # Competing copies may prepare the same offline result but only one may publish it.
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(lambda task: queue.work(engine, settings, *task), [*claims, claims[0]])
            )
        assert results.count(True) == 3 and results.count(False) == 1
        with Session(engine) as session:
            row = workflow.run_access(session, actor, run_id)
            result = workflow.run_view(session, row)
            assert result["status"] == "COMPLETED" and result["finished"] == 3
            assert (
                session.scalar(
                    select(func.count()).select_from(Attempt).where(Attempt.run_id == run_id)
                )
                == 9
            )
            assert all(j["submission_status"] == "REVIEW_REQUIRED" for j in result["jobs"])
            for statement in [
                "UPDATE grading_jobs SET source_fingerprint='x' WHERE run_id=:run",
                "UPDATE grading_runs SET execution_mode='synchronous' WHERE id=:run",
                "DELETE FROM grading_jobs WHERE run_id=:run",
                "UPDATE grading_job_attempts SET status='PROCESSING' WHERE job_id IN "
                "(SELECT id FROM grading_jobs WHERE run_id=:run)",
            ]:
                with pytest.raises(IntegrityError):
                    session.execute(text(statement), {"run": run_id})
                    session.commit()
                session.rollback()
            assert (
                session.scalar(
                    select(func.count()).select_from(GradingJob).where(GradingJob.run_id == run_id)
                )
                == 3
            )
    finally:
        engine.dispose()
