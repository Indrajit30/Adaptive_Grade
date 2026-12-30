import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.domain.documents import RecognitionJobCreate
from backend.app.domain.requests import AssignmentCreate
from backend.app.domain.rubric import Rubric
from backend.app.models import ProviderCall, TranscriptionRequest
from backend.app.seed import COURSE_ID, seed
from backend.app.services import automatic_recognition as recognition
from backend.app.services import documents, workflow
from backend.tests.test_automatic_recognition import layout
from backend.tests.test_documents import make_pdf
from backend.tests.test_openai_grading import live_settings, mock_sdk, response_body

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="Disposable PostgreSQL not configured"
)


def test_postgres_one_dispatch_cancellation_and_durable_authorization(
    tmp_path, monkeypatch, rubric_data
):
    config = Config("alembic.ini")
    config.attributes["database_url"] = os.environ["TEST_DATABASE_URL"]
    command.upgrade(config, "head")
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    settings = live_settings(tmp_path).model_copy(update={"vision_transcription_enabled": True})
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
                    course_id=COURSE_ID, title="Synthetic recognition concurrency", max_points="10"
                ),
            )
            rubric = workflow.create_rubric(
                session, actor, UUID(assignment["id"]), Rubric.model_validate(rubric_data)
            )
            workflow.approve_rubric(session, actor, UUID(rubric["id"]), rubric["revision"])
            doc = documents.upload(
                session,
                actor,
                UUID(assignment["id"]),
                make_pdf(["scan"], image_only=True),
                str(uuid4()),
            )
            job = recognition.create(
                session,
                actor,
                UUID(doc["id"]),
                RecognitionJobCreate(
                    idempotency_key=str(uuid4()),
                    allow_live=True,
                    content_authorized=True,
                    spend_cap_usd="0.50",
                ),
            )
        body = response_body(layout())
        body["model"] = "gpt-5.4-mini"

        def block(_request):
            entered.set()
            assert release.wait(15)

        calls = mock_sdk(monkeypatch, body, on_request=block)
        with ThreadPoolExecutor(max_workers=2) as pool:
            worker = pool.submit(recognition.process_one, engine, settings)
            assert entered.wait(15)
            assert not pool.submit(recognition.process_one, engine, settings).result(timeout=10)
            with Session(engine) as session:
                cancelled = recognition.cancel(session, actor, UUID(job["id"]))
                assert cancelled["status"] == "CANCELLED"
            release.set()
            assert worker.result(timeout=15)
        assert len(calls) == 1
        with Session(engine) as session:
            final = recognition.view(session, recognition.access(session, actor, UUID(job["id"])))
            assert final["status"] == "CANCELLED"
            assert final["provider_call_count"] == 1
            call = session.scalar(
                select(ProviderCall)
                .join(
                    TranscriptionRequest,
                    ProviderCall.transcription_request_id == TranscriptionRequest.id,
                )
                .where(TranscriptionRequest.document_id == UUID(doc["id"]))
            )
            assert call.status == "SUCCEEDED" and call.usage_cost_usd > 0
            for statement in (
                "UPDATE recognition_jobs SET spend_cap_usd=2 WHERE id=:id",
                "UPDATE recognition_jobs SET status='QUEUED' WHERE id=:id",
                "DELETE FROM recognition_jobs WHERE id=:id",
            ):
                with pytest.raises(IntegrityError):
                    session.execute(text(statement), {"id": UUID(job["id"])})
                session.rollback()
    finally:
        release.set()
        engine.dispose()
