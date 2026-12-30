import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.main import app
from backend.app.models import (
    ConfirmedTranscription,
    DocumentUpload,
    RecognitionJob,
    TranscriptionRequest,
)
from backend.app.providers import page_locator
from backend.app.providers.pricing import load_vision_price
from backend.app.services import automatic_recognition as recognition
from backend.app.services import budget
from backend.tests.test_documents import make_pdf, upload_pdf
from backend.tests.test_openai_grading import mock_sdk, response_body
from backend.tests.test_transcriptions import ai, manual, sdk, wire
from backend.tests.test_transcriptions import context as context  # noqa: F401


@pytest.fixture
def one_page(context):
    client, _, settings = context
    result = upload_pdf(client, make_pdf(["scan"], image_only=True), key="auto-one-page")
    assert result.status_code == 201
    return client, result.json(), settings


def layout(**changes):
    return {
        "disposition": "questions",
        "regions": [
            {
                "question_id": "Q2",
                "bbox": [0.05, 0.05, 0.95, 0.95],
                "anchor": "Question 2",
                "uncertain": False,
            }
        ],
        "warnings": [],
        **changes,
    }


def start(client, doc, **changes):
    return client.post(
        f"/api/v1/documents/{doc['id']}/recognition-jobs",
        json={
            "idempotency_key": "auto-paper",
            "spend_cap_usd": "0.50",
            "allow_live": True,
            "content_authorized": True,
            **changes,
        },
    )


def dispatch(monkeypatch, session, settings, proposal, model="gpt-5.4-mini"):
    body = response_body(proposal)
    body["model"] = model
    calls = mock_sdk(monkeypatch, body)
    assert recognition.process_one(session.get_bind().engine, settings)
    session.expire_all()
    return calls


def test_whole_paper_locates_reads_and_escalates_into_unconfirmed_mapping_drafts(
    one_page, session, monkeypatch
):
    client, doc, settings = one_page
    result = start(client, doc)
    assert result.status_code == 201, result.text
    identifier = result.json()["id"]
    assert start(client, doc).json()["id"] == identifier
    assert start(client, doc, spend_cap_usd="0.40").status_code == 409
    assert start(client, doc, idempotency_key="another-click").json()["id"] == identifier
    calls = dispatch(monkeypatch, session, settings, layout())
    sent = json.loads(calls[0].content)
    assert "reference_answer" not in json.dumps(sent)
    assert "93" not in json.dumps(sent["input"][0]["content"][0])
    assert not client.get(f"/api/v1/documents/{doc['id']}").json()["reading_suggestions"]
    assert client.get(f"/api/v1/documents/{doc['id']}/transcription-requests").json() == []
    unclear = {
        **wire("ambiguous", "x = [unclear]"),
        "uncertainties": [{"quote": "[unclear]", "description": "Unreadable digit"}],
    }
    calls += dispatch(monkeypatch, session, settings, unclear)
    halfway = client.get(f"/api/v1/recognition-jobs/{identifier}").json()
    assert halfway["progress"]["tier"] == 2
    calls += dispatch(monkeypatch, session, settings, wire(), model="gpt-5.4")
    final = client.get(f"/api/v1/documents/{doc['id']}").json()
    job = final["recognition_job"]
    assert job["status"] == "REVIEW_REQUIRED"
    assert job["progress"]["completed_pages"] == 1
    assert job["provider_call_count"] == len(calls) == 3
    assert Decimal(job["budget_used_usd"]) < Decimal("0.50")
    reading = final["reading_suggestions"][0]
    assert len(final["reading_suggestions"]) == 1
    assert reading["question_id"] == "Q2"
    assert reading["model"] == "gpt-5.4"
    assert reading["proposal"]["text"] == wire()["text"]
    assert not final["checked_readings"]
    assert final["state"] == "MAPPING_REQUIRED"
    assert session.scalar(select(func.count()).select_from(ConfirmedTranscription)) == 0
    assert not recognition.process_one(session.get_bind().engine, settings)
    assert client.get(f"/api/v1/transcription-requests/{reading['id']}/crop").status_code == 200
    confirmed = manual(
        client,
        doc,
        bbox=reading["bbox"],
        ai_request_id=reading["id"],
        text=reading["proposal"]["text"],
        reason="Checked against the original",
    )
    assert confirmed.status_code == 201, confirmed.text
    layout_request = session.scalar(
        select(TranscriptionRequest).where(
            TranscriptionRequest.crop_metadata["operation"].as_string() == "page_layout"
        )
    )
    invalid = manual(
        client,
        doc,
        question_id=layout_request.question_id,
        bbox=layout_request.bbox,
        ai_request_id=str(layout_request.id),
        idempotency_key="reject-layout-as-answer",
        reason="Cannot use layout as text",
    )
    assert invalid.status_code == 422


def test_clear_reading_does_not_escalate_and_cancel_retains_accounting(
    one_page, session, monkeypatch
):
    client, doc, settings = one_page
    job = start(client, doc).json()
    dispatch(monkeypatch, session, settings, layout())
    dispatch(monkeypatch, session, settings, wire())
    final = client.get(f"/api/v1/recognition-jobs/{job['id']}").json()
    assert final["provider_call_count"] == 2
    assert final["status"] == "REVIEW_REQUIRED"
    assert client.post(f"/api/v1/recognition-jobs/{job['id']}/cancel").json() == final


def test_budget_is_enforced_before_dispatch_and_no_retry_on_refresh(one_page, session, monkeypatch):
    client, doc, settings = one_page
    calls = mock_sdk(monkeypatch)
    job = start(client, doc, spend_cap_usd="0.000001").json()
    assert recognition.process_one(session.get_bind().engine, settings)
    result = client.get(f"/api/v1/recognition-jobs/{job['id']}").json()
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["progress"]["flags"][0]["code"] == "BUDGET_LIMIT"
    assert result["provider_call_count"] == 0
    assert calls == []
    assert not recognition.process_one(session.get_bind().engine, settings)
    assert start(client, doc, spend_cap_usd="0.000001").json()["id"] == job["id"]


def test_invalid_layout_escalates_then_stays_unmapped_instead_of_guessing(
    one_page, session, monkeypatch
):
    client, doc, settings = one_page
    job = start(client, doc).json()
    bad = layout(
        regions=[
            {
                "question_id": "invented",
                "bbox": [0, 0, 1, 1],
                "anchor": "unclear",
                "uncertain": False,
            }
        ]
    )
    dispatch(monkeypatch, session, settings, bad)
    dispatch(monkeypatch, session, settings, bad, model="gpt-5.4")
    final = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert final["recognition_job"]["status"] == "QUEUED"
    assert recognition.process_one(session.get_bind().engine, settings)
    final = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert final["recognition_job"]["id"] == job["id"]
    assert final["recognition_job"]["status"] == "REVIEW_REQUIRED"
    assert (
        final["recognition_job"]["progress"]["flags"][0]["code"] == "QUESTION_MAPPING_NEEDS_REVIEW"
    )
    assert final["reading_suggestions"] == []
    assert final["reading_failures"] == []  # Layout errors are not purported answer readings.


def test_lease_recovery_uses_settled_result_without_dispatching_again(
    one_page, session, monkeypatch
):
    client, doc, settings = one_page
    job_id = UUID(start(client, doc).json()["id"])
    dispatch(monkeypatch, session, settings, layout())
    # Simulate process death after saving the layout result, before checkpointing progress.
    with Session(session.get_bind().engine) as worker:
        job = worker.get(RecognitionJob, job_id)
        job.progress = {**job.progress, "phase": "layout", "regions": []}
        job.status, job.lease_token = "PROCESSING", UUID(int=45)
        job.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        worker.commit()
    calls = mock_sdk(monkeypatch)
    assert recognition.process_one(session.get_bind().engine, settings)
    assert calls == []
    assert client.get(f"/api/v1/recognition-jobs/{job_id}").json()["progress"]["phase"] == "read"


def test_cancel_before_dispatch_and_cross_tenant_access(one_page, session, monkeypatch):
    client, doc, settings = one_page
    assert start(client, doc, allow_live=False).status_code == 422
    assert start(client, doc, content_authorized=False).status_code == 422
    assert start(client, doc, spend_cap_usd="999").status_code == 422
    job = start(client, doc).json()
    calls = mock_sdk(monkeypatch)
    assert (
        client.post(f"/api/v1/recognition-jobs/{job['id']}/cancel").json()["status"] == "CANCELLED"
    )
    assert not recognition.process_one(session.get_bind().engine, settings)
    assert not calls
    app.dependency_overrides[get_actor] = lambda: Actor(UUID(int=90), UUID(int=91))
    try:
        assert client.get(f"/api/v1/recognition-jobs/{job['id']}").status_code == 404
        assert client.get(f"/api/v1/documents/{doc['id']}/recognition-job").status_code == 404
        assert client.post(f"/api/v1/recognition-jobs/{job['id']}/cancel").status_code == 404
    finally:
        app.dependency_overrides.pop(get_actor)


def test_job_authorization_and_terminal_history_cannot_be_changed(one_page, session):
    client, doc, _ = one_page
    identifier = start(client, doc).json()["id"]
    with pytest.raises(IntegrityError):
        session.execute(
            text("UPDATE recognition_jobs SET spend_cap_usd=10 WHERE id=:id"),
            {"id": identifier.replace("-", "")},
        )
    session.rollback()
    client.post(f"/api/v1/recognition-jobs/{identifier}/cancel")
    with pytest.raises(IntegrityError):
        session.execute(
            text("UPDATE recognition_jobs SET status='QUEUED' WHERE id=:id"),
            {"id": identifier.replace("-", "")},
        )
    session.rollback()


def test_locator_rejects_overlap_and_unbounded_geometry():
    a = layout()["regions"][0]
    with pytest.raises(ValueError, match="Overlapping"):
        page_locator.convert(page_locator.Layout.model_validate(layout(regions=[a, a])), ["Q2"])
    with pytest.raises(ValueError):
        page_locator.convert(
            page_locator.Layout.model_validate(layout(regions=[{**a, "bbox": [-0.1, 0, 1, 1]}])),
            ["Q2"],
        )


@pytest.mark.parametrize("unclear", [False, True])
def test_existing_whole_page_reading_is_reused_and_only_uncertainty_gets_another_call(
    one_page, session, monkeypatch, unclear
):
    client, doc, settings = one_page
    sdk(
        monkeypatch,
        wire("ambiguous" if unclear else "answered", "[unclear]" if unclear else "x = 2"),
    )
    old = ai(client, doc, bbox=[0.015, 0.04, 0.995, 0.98]).json()
    job = start(client, doc).json()
    no_calls = mock_sdk(monkeypatch)
    engine = session.get_bind().engine
    assert recognition.process_one(engine, settings)  # Reuse the human-selected question region.
    assert recognition.process_one(engine, settings)  # Reuse its saved first reading.
    assert no_calls == []
    if unclear:
        dispatch(monkeypatch, session, settings, wire(), model="gpt-5.4")
    final = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert final["recognition_job"]["id"] == job["id"]
    assert final["recognition_job"]["status"] == "REVIEW_REQUIRED"
    assert final["recognition_job"]["provider_call_count"] == int(unclear)
    assert len(final["reading_suggestions"]) == 1
    record = final["recognition_job"]["progress"]["readings"][0]
    assert record["human_review_required"]
    assert record["first_request_id"] == old["id"] if unclear else record["request_id"] == old["id"]
    assert not final["checked_readings"]


def test_continuation_pages_remain_separate_source_linked_drafts(context, session, monkeypatch):
    client, doc, settings = context
    job = start(client, doc).json()
    for page in range(2):
        sent = dispatch(monkeypatch, session, settings, layout())
        payload = json.loads(json.loads(sent[0].content)["input"][0]["content"][0]["text"])
        assert payload["previous_question_hint"] == ("Q2" if page else None)
        dispatch(monkeypatch, session, settings, wire())
    final = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert final["recognition_job"]["id"] == job["id"]
    assert final["recognition_job"]["status"] == "REVIEW_REQUIRED"
    assert final["recognition_job"]["progress"]["completed_pages"] == 2
    assert {r["page"] for r in final["reading_suggestions"]} == {1, 2}
    assert {r["question_id"] for r in final["reading_suggestions"]} == {"Q2"}
    assert len(final["reading_suggestions"]) == 2


def test_atomic_paper_budget_covers_distinct_requests_and_rejects_stale_workers(one_page, session):
    client, doc, settings = one_page
    job = session.get(RecognitionJob, UUID(start(client, doc).json()["id"]))
    token = uuid4()
    job.status, job.lease_token = "PROCESSING", token
    job.lease_until = datetime.now(UTC) + timedelta(seconds=300)
    document = session.get(DocumentUpload, UUID(doc["id"]))
    rows = []
    for _ in range(2):
        row = TranscriptionRequest(
            tenant_id=settings.dev_tenant_id,
            document_id=document.id,
            requested_by=settings.dev_user_id,
            crop_file_id=document.file_id,
            question_id="Q2",
            page=1,
            bbox=[0, 0, 1, 1],
            model="gpt-5.4-mini",
            crop_metadata={"job_id": str(job.id), "lease_token": str(token)},
            idempotency_key=str(uuid4()),
            request_hash="a" * 64,
            spend_cap_usd=Decimal("0.50"),
        )
        session.add(row)
        rows.append(row)
    session.commit()
    identifiers = [r.id for r in rows]
    session.commit()

    def reserve(identifier, amount):
        return budget.reserve(
            session.get_bind().engine,
            tenant_id=settings.dev_tenant_id,
            transcription_request_id=identifier,
            amount=Decimal(amount),
            run_cap=Decimal("0.50"),
            monthly_cap=Decimal("25"),
            model="gpt-5.4-mini",
            prompt_version="synthetic-budget-test",
            input_hash="b" * 64,
            pricing=load_vision_price("gpt-5.4-mini").snapshot,
        )

    reserve(identifiers[0], "0.30")
    with pytest.raises(budget.BudgetExceeded, match="Paper reading cap"):
        reserve(identifiers[1], "0.30")
    session.refresh(job)
    job.lease_token = uuid4()
    session.commit()
    with pytest.raises(budget.BudgetExceeded, match="authorization is no longer current"):
        reserve(identifiers[1], "0.10")
    # Uncertain accounting from the first owner still consumes the shared paper budget.
    assert recognition.costs(session, job)["budget_used_usd"] == "0.300000000"
