import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.domain.documents import DocumentConfirmation
from backend.app.domain.requests import AssignmentCreate, RunCreate
from backend.app.domain.rubric import Rubric
from backend.app.models import DocumentUpload, ProviderCall, SourceImage
from backend.app.providers import visual_grader
from backend.app.seed import COURSE_ID, seed
from backend.app.services import documents, visual_regrading, visual_sources, workflow
from backend.tests.test_documents import confirmation, make_pdf
from backend.tests.test_openai_grading import live_settings, question
from backend.tests.test_visual_grading import criterion, visual_sdk

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="Disposable PostgreSQL not configured"
)


def test_visual_queue_claims_once_and_protects_source_history(tmp_path, monkeypatch):
    config = Config("alembic.ini")
    config.attributes["database_url"] = os.environ["TEST_DATABASE_URL"]
    command.upgrade(config, "head")
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    settings = live_settings(tmp_path).model_copy(
        update={"vision_transcription_enabled": True, "visual_max_attempts": 1}
    )
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    entered, release = Event(), Event()
    try:
        with Session(engine) as session:
            seed(session)
            assignment = workflow.create_assignment(
                session,
                actor,
                AssignmentCreate(
                    course_id=COURSE_ID, title="Synthetic visual concurrency", max_points="4"
                ),
            )
            rubric = workflow.create_rubric(
                session,
                actor,
                UUID(assignment["id"]),
                Rubric.model_validate(
                    {"max_points": "4", "questions": [question().model_dump(mode="json")]}
                ),
            )
            workflow.approve_rubric(session, actor, UUID(rubric["id"]), rubric["revision"])
            doc = documents.upload(
                session,
                actor,
                UUID(assignment["id"]),
                make_pdf(["scan"], image_only=True),
                str(uuid4()),
            )
            paper = documents.confirm(
                session,
                actor,
                UUID(doc["id"]),
                DocumentConfirmation.model_validate(confirmation(doc)),
            )
            run = visual_regrading.enqueue(
                session,
                actor,
                UUID(assignment["id"]),
                RunCreate(
                    execution_mode="visual_background",
                    grading_strategy="ocr_assisted_visual",
                    provider="openai",
                    allow_live=True,
                    content_authorized=True,
                    spend_cap_usd="0.5",
                    question_ids=["Q1"],
                    rubric_version_id=UUID(rubric["id"]),
                    submission_ids=[UUID(paper["id"])],
                    idempotency_key=str(uuid4()),
                ),
            )
            calls_before = session.scalar(select(func.count()).select_from(ProviderCall))
        renderer = visual_sources.recognition_image
        rendered = Barrier(2)

        def concurrent_render(*args, **kwargs):
            result = renderer(*args, **kwargs)
            rendered.wait(timeout=15)
            return result

        def cache_image():
            with Session(engine) as worker_session:
                document = worker_session.get(DocumentUpload, UUID(doc["id"]))
                return visual_sources.image(worker_session, actor, document, 1, [0, 0, 1, 1])[
                    "source_image_id"
                ]

        with monkeypatch.context() as patch:
            patch.setattr(visual_sources, "recognition_image", concurrent_render)
            with ThreadPoolExecutor(max_workers=2) as pool:
                first_image = pool.submit(cache_image)
                second_image = pool.submit(cache_image)
                assert first_image.result(timeout=30) == second_image.result(timeout=30)
        with Session(engine) as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(SourceImage)
                    .where(SourceImage.document_id == UUID(doc["id"]))
                )
                == 1
            )
        calls = visual_sdk(
            monkeypatch,
            {
                "question_id": "Q1",
                "criteria": [criterion("method", value="1"), criterion("result", value="1")],
            },
        )
        original = visual_grader.generate

        def blocked(**kwargs):
            entered.set()
            assert release.wait(15)
            return original(**kwargs)

        monkeypatch.setattr(visual_grader, "generate", blocked)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(visual_regrading.process_one, engine, settings)
            assert entered.wait(15)
            assert (
                pool.submit(visual_regrading.process_one, engine, settings).result(timeout=5)
                is False
            )
            release.set()
            assert first.result(timeout=15)
        assert len(calls) == 1
        with Session(engine) as session:
            result = workflow.grades_view(session, actor, UUID(paper["id"]))
            assert result["total"] == "4.00" and result["status"] == "READY_FOR_APPROVAL"
            assert (
                session.scalar(select(func.count()).select_from(ProviderCall)) == calls_before + 1
            )
            image = session.scalar(
                select(SourceImage).where(SourceImage.document_id == UUID(doc["id"]))
            )
            for sql, identifier in [
                ("UPDATE source_images SET page=99 WHERE id=:id", image.id),
                ("UPDATE grading_runs SET options='{}' WHERE id=:id", UUID(run["id"])),
            ]:
                with pytest.raises(IntegrityError):
                    session.execute(text(sql), {"id": identifier})
                    session.commit()
                session.rollback()
    finally:
        release.set()
        engine.dispose()
