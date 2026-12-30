import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.config import get_settings
from backend.app.domain.documents import AutomaticExamCreate, DocumentConfirmation
from backend.app.domain.requests import AssignmentCreate
from backend.app.domain.rubric import Rubric
from backend.app.models import AutomaticExam, ConfirmedTranscription, DocumentUpload, ProviderCall
from backend.app.seed import COURSE_ID, seed
from backend.app.services import answer_revisions, automatic_exams, documents, workflow
from backend.tests.test_documents import confirmation, make_pdf

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="Disposable PostgreSQL not configured"
)


def test_concurrent_answer_preparation_reuses_one_copy_without_changing_source(
    tmp_path, monkeypatch, rubric_data
):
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
                    course_id=COURSE_ID, title="Synthetic answer recovery", max_points="10"
                ),
            )
            assignment_id = UUID(assignment["id"])
            rubric = workflow.create_rubric(
                session, actor, assignment_id, Rubric.model_validate(rubric_data)
            )
            workflow.approve_rubric(session, actor, UUID(rubric["id"]), rubric["revision"])
            doc = documents.upload(
                session, actor, assignment_id, make_pdf(image_only=True), str(uuid4())
            )
            paper = documents.confirm(
                session,
                actor,
                UUID(doc["id"]),
                DocumentConfirmation.model_validate(confirmation(doc)),
            )
            source = session.get(DocumentUpload, UUID(doc["id"]))
            old_source = (
                source.extraction,
                source.confirmation,
                source.state,
                source.submission_id,
            )
            calls = session.scalar(select(func.count()).select_from(ProviderCall))
            checked = session.scalar(select(func.count()).select_from(ConfirmedTranscription))

        def prepare(_):
            with Session(engine) as session:
                return answer_revisions.prepare(session, actor, UUID(paper["id"]), str(uuid4()))[
                    "id"
                ]

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(prepare, range(2)))
        assert len(set(ids)) == 1
        with Session(engine) as session:
            source = session.get(DocumentUpload, UUID(doc["id"]))
            assert (
                source.extraction,
                source.confirmation,
                source.state,
                source.submission_id,
            ) == old_source
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(DocumentUpload)
                    .where(DocumentUpload.assignment_id == assignment_id)
                )
                == 2
            )
            assert session.scalar(select(func.count()).select_from(ProviderCall)) == calls
            assert (
                session.scalar(select(func.count()).select_from(ConfirmedTranscription)) == checked
            )
    finally:
        engine.dispose()


def test_automatic_exam_concurrent_clicks_and_worker_claims_do_not_duplicate_work(
    tmp_path, monkeypatch, rubric_data
):
    url = os.environ["TEST_DATABASE_URL"]
    config = Config("alembic.ini")
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    engine = create_engine(url)
    settings = get_settings().model_copy(
        update={
            "storage_root": tmp_path / "storage",
            "llm_provider": "openai",
            "live_api_enabled": True,
            "vision_transcription_enabled": True,
        }
    )
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    started, release = Event(), Event()
    try:
        with Session(engine) as session:
            seed(session)
            assignment = workflow.create_assignment(
                session,
                actor,
                AssignmentCreate(
                    course_id=COURSE_ID, title="Synthetic automatic concurrency", max_points="10"
                ),
            )
            rubric = workflow.create_rubric(
                session, actor, UUID(assignment["id"]), Rubric.model_validate(rubric_data)
            )
            workflow.approve_rubric(session, actor, UUID(rubric["id"]), rubric["revision"])
            doc = documents.upload(
                session, actor, UUID(assignment["id"]), make_pdf(image_only=True), str(uuid4())
            )
            before = session.scalar(select(func.count()).select_from(ProviderCall))
        data = AutomaticExamCreate(
            pseudonym="synthetic-auto",
            idempotency_key="one-click",
            spend_cap_usd="0.5",
            allow_live=True,
            content_authorized=True,
        )

        def create(_):
            with Session(engine) as session:
                return automatic_exams.create(session, actor, UUID(doc["id"]), data)["id"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(create, range(2)))
        assert len(set(ids)) == 1

        def blocked_advance(session, actor, job):
            started.set()
            assert release.wait(10)
            return False

        monkeypatch.setattr(automatic_exams, "advance", blocked_advance)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(automatic_exams.process_one, engine, settings)
            assert started.wait(10)
            assert (
                pool.submit(automatic_exams.process_one, engine, settings).result(timeout=5)
                is False
            )
            release.set()
            assert first.result(timeout=5) is False
        with Session(engine) as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(AutomaticExam)
                    .where(AutomaticExam.document_id == UUID(doc["id"]))
                )
                == 1
            )
            assert session.get(DocumentUpload, UUID(doc["id"])).state == "MAPPING_REQUIRED"
            assert session.scalar(select(func.count()).select_from(ProviderCall)) == before
    finally:
        release.set()
        engine.dispose()
