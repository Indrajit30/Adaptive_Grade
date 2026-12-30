from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from backend.app.api.dependencies import Actor, get_actor
from backend.app.domain.requests import AssignmentCreate
from backend.app.domain.rubric import Rubric
from backend.app.main import app
from backend.app.models import (
    AutomaticExam,
    ConfirmedTranscription,
    DocumentUpload,
    ProviderCall,
    Run,
)
from backend.app.seed import COURSE_ID
from backend.app.services import automatic_exams as exams
from backend.app.services import documents, workflow
from backend.tests.test_automatic_recognition import dispatch, layout
from backend.tests.test_automatic_recognition import one_page as one_page
from backend.tests.test_documents import make_pdf, upload_pdf
from backend.tests.test_openai_grading import ANSWER, mock_sdk, question, response_body
from backend.tests.test_openai_grading import wire as grade_wire
from backend.tests.test_transcriptions import ai, sdk, wire
from backend.tests.test_transcriptions import context as context


def start(client, doc, **changes):
    return client.post(
        f"/api/v1/documents/{doc['id']}/automatic-exams",
        json={
            "pseudonym": "synthetic-auto",
            "idempotency_key": "auto-exam",
            "spend_cap_usd": "0.5",
            "allow_live": True,
            "content_authorized": True,
            **changes,
        },
    )


def tick(session, settings):
    result = exams.process_one(session.get_bind().engine, settings)
    session.expire_all()
    return result


def isolated_doc(client, session, settings, q, *, raw=None):
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    assignment = workflow.create_assignment(
        session,
        actor,
        AssignmentCreate(
            course_id=COURSE_ID, title="Synthetic automatic exam", max_points=q["max_points"]
        ),
    )
    rubric = workflow.create_rubric(
        session,
        actor,
        UUID(assignment["id"]),
        Rubric.model_validate({"max_points": q["max_points"], "questions": [q]}),
    )
    workflow.approve_rubric(session, actor, UUID(rubric["id"]), rubric["revision"])
    response = client.post(
        f"/api/v1/assignments/{assignment['id']}/documents",
        content=raw or make_pdf(["scan"], image_only=True),
        headers={"Content-Type": "application/pdf", "Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 201, response.text
    return response.json(), assignment["id"]


def numeric_question():
    return {
        "id": "Q2",
        "type": "numeric",
        "max_points": "3",
        "expected": {"value": "2.18", "abs_tol": "0.01"},
        "criteria": [{"id": "result", "description": "Correct result", "max_points": "3"}],
    }


def test_clear_saved_scan_goes_to_grading_without_human_transcription_or_more_reading(
    context, session, monkeypatch
):
    client, _, settings = context
    doc, assignment = isolated_doc(client, session, settings, numeric_question())
    calls = sdk(monkeypatch, wire(value="2.18"))
    assert ai(client, doc).status_code == 201
    job = start(client, doc).json()
    assert tick(session, settings)
    assert tick(session, settings)
    saved = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    assert saved["status"] == "READY_FOR_APPROVAL", saved
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert Decimal(grades["total"]) == 3 and grades["questions"][0]["review"] is None
    assert grades["grading_readiness"] is None
    source = session.get(DocumentUpload, UUID(doc["id"]))
    assert (
        source.confirmation["mode"] == "automatic"
        and source.confirmed_by is None
        and source.confirmed_at is None
    )
    assert session.scalar(select(func.count()).select_from(ConfirmedTranscription)) == 0
    assert len(calls) == 1
    assert not tick(session, settings)
    assert start(client, doc).json()["id"] == job["id"]
    assert len(client.get(f"/api/v1/assignments/{assignment}/automatic-exams").json()) == 1
    assert grades["status"] != "APPROVED"


def test_uncertain_reading_only_flags_affected_questions_without_fabricating_marks(
    one_page, session, monkeypatch
):
    client, doc, settings = one_page
    sdk(monkeypatch, wire("ambiguous", "2.[unclear]"))
    assert ai(client, doc).status_code == 201
    job = start(client, doc).json()
    assert tick(session, settings) and tick(session, settings)
    saved = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    assert saved["status"] == "REVIEW_REQUIRED"
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert grades["grading_readiness"] is None
    assert all(q["points"] is None for q in grades["questions"])
    q2 = next(q for q in grades["questions"] if q["question_id"] == "Q2")
    assert q2["answer_text"] == "2.[unclear]" and q2["review"]
    assert "HANDWRITING_NEEDS_REVIEW" in q2["review"]["reason"]
    assert (
        client.post(
            f"/api/v1/submissions/{saved['submission_id']}/approve",
            json={"expected_revision": grades["revision"]},
        ).status_code
        == 409
    )


def test_automatic_reading_then_grading_advances_without_ui_clicks(one_page, session, monkeypatch):
    client, doc, settings = one_page
    job = start(client, doc).json()
    tick(session, settings)
    assert client.get(f"/api/v1/automatic-exams/{job['id']}").json()["status"] == "READING"
    calls = dispatch(monkeypatch, session, settings, layout())
    calls += dispatch(monkeypatch, session, settings, wire(value="2.18"))
    assert tick(session, settings) and tick(session, settings)
    result = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    assert result["status"] == "REVIEW_REQUIRED"  # Q1/Q3 missing, Q2 graded normally.
    grades = client.get(f"/api/v1/submissions/{result['submission_id']}/grades").json()
    assert next(q for q in grades["questions"] if q["question_id"] == "Q2")["points"] == "3.00"
    assert next(q for q in grades["questions"] if q["question_id"] == "Q2")["review"] is None
    assert len(calls) == 2


def test_text_mapping_dispatches_mock_ai_grading_and_can_only_be_released_by_human(
    context, session, monkeypatch
):
    client, _, settings = context
    doc, _ = isolated_doc(
        client,
        session,
        settings,
        question().model_dump(mode="json"),
        raw=make_pdf(["Q1: " + ANSWER]),
    )
    calls = mock_sdk(monkeypatch, response_body(grade_wire()))
    job = start(client, doc).json()
    assert tick(session, settings) and tick(session, settings)
    result = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    assert result["status"] == "READY_FOR_APPROVAL", result
    assert len(calls) == 1
    grades = client.get(f"/api/v1/submissions/{result['submission_id']}/grades").json()
    assert grades["total"] == "4.00" and grades["status"] == "READY_FOR_APPROVAL"
    assert not tick(session, settings) and len(calls) == 1
    approval = client.post(
        f"/api/v1/submissions/{result['submission_id']}/approve",
        json={"expected_revision": grades["revision"]},
    )
    assert approval.status_code == 200, approval.text
    assert client.get(f"/api/v1/automatic-exams/{job['id']}").json()["status"] == "APPROVED"


def test_identical_pdf_reuses_source_bound_readings_without_reading_charge(
    one_page, session, monkeypatch
):
    client, doc, settings = one_page
    calls = sdk(monkeypatch, wire(value="2.18"))
    assert ai(client, doc).status_code == 201
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    raw = documents.original_bytes(session, actor, session.get(DocumentUpload, UUID(doc["id"])))
    duplicate = upload_pdf(client, raw, key="same-exam-new-upload").json()
    job = start(client, duplicate).json()
    assert tick(session, settings) and tick(session, settings)
    result = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    assert Decimal(result["known_cost_usd"]) == 0
    assert result["reading"] is None and len(calls) == 1
    saved = client.get(f"/api/v1/documents/{duplicate['id']}").json()
    assert saved["reading_suggestions"][0]["crop_metadata"]["source_document_id"] == doc["id"]
    assert session.get(DocumentUpload, UUID(doc["id"])).state == "MAPPING_REQUIRED"


def test_consent_limits_tenant_and_immutable_authorization(one_page, session):
    client, doc, settings = one_page
    assert start(client, doc, allow_live=False).status_code == 422
    assert start(client, doc, spend_cap_usd="10").status_code == 422
    job = start(client, doc).json()
    assert start(client, doc, spend_cap_usd="0.4").status_code == 409
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), uuid4())
    try:
        assert client.get(f"/api/v1/automatic-exams/{job['id']}").status_code == 404
    finally:
        app.dependency_overrides.pop(get_actor)
    with pytest.raises(IntegrityError):
        session.execute(
            text("UPDATE automatic_exams SET spend_cap_usd=10 WHERE id=:id"),
            {"id": UUID(job["id"]).hex},
        )
        session.commit()
    session.rollback()


def test_expired_grading_lease_never_redispatches_an_existing_run(context, session, monkeypatch):
    client, _, settings = context
    doc, _ = isolated_doc(
        client,
        session,
        settings,
        question().model_dump(mode="json"),
        raw=make_pdf(["Q1: " + ANSWER]),
    )
    job = start(client, doc).json()
    assert tick(session, settings)
    row = session.get(AutomaticExam, UUID(job["id"]))
    session.add(
        Run(
            tenant_id=row.tenant_id,
            assignment_id=session.get(DocumentUpload, row.document_id).assignment_id,
            rubric_version_id=UUID(doc["rubric_version_id"]),
            idempotency_key=f"automatic:{row.id}",
            status="GRADING",
            provider="openai",
            spend_cap_usd=Decimal("0.5"),
        )
    )
    row.lease_until, row.lease_token = datetime.now(UTC) - timedelta(seconds=1), uuid4()
    session.commit()
    calls = mock_sdk(monkeypatch)
    assert tick(session, settings)
    session.refresh(row)
    assert row.status == "FAILED" and row.error_code == "GRADING_INTERRUPTED"
    assert calls == []
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0


def test_paper_cap_exhaustion_stops_before_new_grading_calls(context, session, monkeypatch):
    client, _, settings = context
    doc, _ = isolated_doc(client, session, settings, numeric_question())
    calls = sdk(monkeypatch, wire(value="2.18"))
    ai(client, doc)
    result = start(client, doc, spend_cap_usd="0.000001")
    assert result.status_code == 201
    tick(session, settings)
    tick(session, settings)
    job = client.get(f"/api/v1/automatic-exams/{result.json()['id']}").json()
    assert job["status"] == "FAILED"
    assert len(calls) == 1
    assert session.scalar(select(func.count()).select_from(Run)) == 0
    assert Decimal(job["known_cost_usd"]) > Decimal(job["spend_cap_usd"])


def test_ambiguous_typed_headings_are_not_silently_accepted(context, session, monkeypatch):
    client, _, settings = context
    doc, _ = isolated_doc(
        client, session, settings, numeric_question(), raw=make_pdf(["Q2: 2.18\nQ2: 9.99"])
    )
    calls = mock_sdk(monkeypatch)
    job = start(client, doc).json()
    assert tick(session, settings) and tick(session, settings)
    result = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    assert result["status"] == "REVIEW_REQUIRED"
    grades = client.get(f"/api/v1/submissions/{result['submission_id']}/grades").json()
    assert grades["questions"][0]["points"] is None
    assert "SOURCE_MAPPING_REVIEW_REQUIRED" in grades["questions"][0]["review"]["reason"]
    assert calls == []


def test_paper_display_rename_preserves_history_and_lists_saved_marks(
    context, session, monkeypatch
):
    from backend.app.models import Submission

    client, _, settings = context
    doc, assignment = isolated_doc(
        client,
        session,
        settings,
        question().model_dump(mode="json"),
        raw=make_pdf(["Q1: " + ANSWER]),
    )
    calls = mock_sdk(monkeypatch, response_body(grade_wire()))
    job = start(client, doc).json()
    assert tick(session, settings) and tick(session, settings)
    before = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    assert Decimal(before["total"]) == 4
    assert Decimal(before["max_points"]) == 4
    old_grades = client.get(f"/api/v1/submissions/{before['submission_id']}/grades").json()
    result = client.patch(
        f"/api/v1/automatic-exams/{job['id']}/label",
        json={"name": "  Student A final  ", "expected_revision": 0},
    )
    assert result.status_code == 200, result.text
    assert result.json()["pseudonym"] == "Student A final"
    assert result.json()["label_revision"] == 1
    assert result.json()["total"] == before["total"]
    assert (
        client.patch(
            f"/api/v1/automatic-exams/{job['id']}/label",
            json={"name": "Stale rename", "expected_revision": 0},
        ).status_code
        == 409
    )
    grades = client.get(f"/api/v1/submissions/{before['submission_id']}/grades").json()
    assert grades["pseudonym"] == "Student A final"
    assert grades["questions"] == old_grades["questions"] and grades["cost"] == old_grades["cost"]
    listed = client.get(f"/api/v1/assignments/{assignment}").json()["submissions"]
    assert listed[0]["pseudonym"] == "Student A final"
    assert session.get(Submission, UUID(before["submission_id"])).pseudonym == "synthetic-auto"
    assert session.get(AutomaticExam, UUID(job["id"])).pseudonym == "synthetic-auto"
    assert len(calls) == 1
    assert (
        client.patch(
            f"/api/v1/automatic-exams/{job['id']}/label",
            json={"name": "   ", "expected_revision": 1},
        ).status_code
        == 422
    )


def test_paper_without_grades_does_not_display_zero_as_a_score(one_page, session):
    client, doc, _ = one_page
    job = start(client, doc).json()
    assert job["total"] is None and job["provisional_points"] is None
    assert Decimal(job["unresolved_maximum"]) == Decimal(job["max_points"])


def test_typed_scan_pins_only_two_reading_models(one_page, session, monkeypatch):
    from backend.app.models import RecognitionJob
    from backend.tests.test_three_tier_cascade import MODELS, configured

    client, doc, settings = one_page
    settings = configured(settings)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    response = start(client, doc, grading_strategy="auto", model_profile="typed-economy")
    assert response.status_code == 201, response.text
    job = response.json()
    tick(session, settings)
    saved = session.get(AutomaticExam, UUID(job["id"]))
    reading = session.get(RecognitionJob, saved.reading_job_id)
    assert saved.options["model_profile"] == "typed-economy"
    assert reading.policy["models"] == MODELS[:2]
