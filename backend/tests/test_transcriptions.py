import base64
import json
import os
from decimal import Decimal
from uuid import UUID, uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.main import app
from backend.app.models import ConfirmedTranscription, TranscriptionRequest
from backend.app.providers.pricing import image_token_bound, load_vision_price
from backend.app.seed import seed
from backend.app.services import pdf_parser, workflow
from backend.tests.test_documents import confirmation, make_pdf, upload_pdf
from backend.tests.test_openai_grading import live_settings, mock_sdk, question, response_body
from backend.tests.test_openai_grading import wire as grade_wire
from backend.tests.test_rubric_imports import new_assignment
from backend.tests.test_workflow import approve, run

BOX = [0.1, 0.1, 0.6, 0.4]


def wire(status="answered", value="SE = 4/sqrt(16) = 1."):
    return {
        "region_id": "r0",
        "status": status,
        "text": value,
        "uncertainties": [],
        "notes": "Visible work only.",
    }


def sdk(monkeypatch, value=None, **kwargs):
    body = response_body(value if value is not None else wire())
    body["model"] = "gpt-5.4-mini"
    return mock_sdk(monkeypatch, body, **kwargs)


@pytest.mark.parametrize("nested,expected", [(0, "COMPLETED"), (1, "FAILED")])
def test_nested_cache_write_usage_preserves_zero_counters_and_holds_unpriced_writes(
    context, monkeypatch, nested, expected
):
    client, doc, _settings = context
    body = response_body(wire())
    body["model"] = "gpt-5.4-mini-2026-03-17"
    body["usage"]["input_tokens_details"].update(
        {
            "cache_write_tokens": 0,
            "cache_write_tokens_details": {"ttl_12h_tokens": nested, "ttl_30m_tokens": 0},
        }
    )
    requests = mock_sdk(monkeypatch, body)
    result = ai(client, doc).json()
    assert result["status"] == expected
    assert len(requests) == 1
    if nested:
        assert result["actual_cost_usd"] is None
        assert result["error_code"] == "PROVIDER_USAGE_UNCERTAIN"
    else:
        assert result["actual_cost_usd"] is not None
        assert result["proposal"]["text"] == wire()["text"]


@pytest.fixture
def context(session, monkeypatch, tmp_path):
    settings = live_settings(tmp_path).model_copy(update={"vision_transcription_enabled": True})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    seed(session)
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            approve(client)
            response = upload_pdf(client, make_pdf(image_only=True))
            assert response.status_code == 201, response.text
            yield client, response.json(), settings
    finally:
        app.dependency_overrides.clear()


def manual(client, doc, **changes):
    data = {
        "question_id": "Q2",
        "page": 1,
        "bbox": BOX,
        "text": "2.18",
        "status": "answered",
        "reviewed": True,
        "idempotency_key": "manual-1",
        **changes,
    }
    return client.post(f"/api/v1/documents/{doc['id']}/transcriptions", json=data)


def ai(client, doc, **changes):
    return client.post(
        f"/api/v1/documents/{doc['id']}/transcription-requests",
        json={
            "question_id": "Q2",
            "page": 1,
            "bbox": BOX,
            "idempotency_key": "ai-1",
            "spend_cap_usd": "0.10",
            "allow_live": True,
            "content_authorized": True,
            **changes,
        },
    )


def mapping(client, doc, region, status="answered"):
    payload = confirmation(doc)
    payload["answers"] = [
        {
            "question_id": q["id"],
            "status": status if q["id"] == region["question_id"] else "illegible",
            "ranges": [],
            "transcription_ids": [region["id"]] if q["id"] == region["question_id"] else [],
        }
        for q in doc["questions"]
    ]
    return client.post(f"/api/v1/documents/{doc['id']}/confirm", json=payload)


def test_manual_scan_transcription_is_offline_source_grounded_and_requires_grade_review(
    context, session, monkeypatch
):
    client, doc, settings = context
    monkeypatch.setattr(
        workflow,
        "get_settings",
        lambda: settings.model_copy(
            update={
                "live_api_enabled": False,
                "llm_provider": "fake",
                "vision_transcription_enabled": False,
            }
        ),
    )
    calls = sdk(monkeypatch)
    response = manual(client, doc)
    assert response.status_code == 201, response.text
    region = response.json()
    assert manual(client, doc).json()["id"] == region["id"]
    assert manual(client, doc, text="different").status_code == 409
    assert client.get(f"/api/v1/documents/{doc['id']}/transcriptions").json() == [region]
    result = mapping(client, doc, region)
    assert result.status_code == 201, result.text
    identifier = result.json()["id"]
    assert run(client, identifier).json()["status"] == "COMPLETED"
    grades = client.get(f"/api/v1/submissions/{identifier}/grades").json()
    numeric = next(q for q in grades["questions"] if q["question_id"] == "Q2")
    assert numeric["points"] == "3.00" and numeric["state"] == "NEEDS_REVIEW"
    assert numeric["answer_text"] == "2.18"
    assert numeric["source"]["transcriptions"][0]["id"] == region["id"]
    evidence = numeric["criteria"][0]["evidence"][0]
    assert evidence["bbox"] == BOX and evidence["page"] == 1 and evidence["sha256"] == doc["sha256"]
    assert evidence.get("text_start") is None  # Human text is not embedded PDF extraction.
    assert not calls
    assert manual(client, doc, idempotency_key="after-confirm").status_code == 409
    row = session.get(ConfirmedTranscription, UUID(region["id"]))
    with pytest.raises(ValueError, match="append-only"):
        row.text = "overwrite"
        session.flush()
    session.rollback()
    with pytest.raises(IntegrityError):
        session.execute(text("UPDATE confirmed_transcriptions SET text='changed'"))
    session.rollback()


def test_vision_request_sends_only_crop_and_requires_separate_human_confirmation(
    context, session, monkeypatch
):
    client, doc, _ = context
    calls = sdk(monkeypatch)
    result = ai(client, doc)
    assert result.status_code == 201, result.text
    job = result.json()
    assert job["status"] == "COMPLETED" and len(calls) == 1
    assert job["provider_call_count"] == 1 and Decimal(job["actual_cost_usd"]) > 0
    assert client.get(f"/api/v1/documents/{doc['id']}/transcriptions").json() == []
    request = json.loads(calls[0].content)
    content = request["input"][0]["content"]
    assert (
        request["model"] == "gpt-5.4-mini" and request["tools"] == [] and request["store"] is False
    )
    assert request["text"]["format"]["strict"] is True and content[1]["detail"] == "original"
    assert json.loads(content[0]["text"]) == {
        "region_id": "r0",
        "task": "transcribe_visible_work_only",
    }
    png = base64.b64decode(content[1]["image_url"].split(",")[1])
    downloaded = client.get(f"/api/v1/transcription-requests/{job['id']}/crop")
    assert downloaded.content == png and png.startswith(b"\x89PNG")
    assert downloaded.headers["cache-control"] == "private, no-store"
    assert ai(client, doc).json()["id"] == job["id"] and len(calls) == 1
    assert ai(client, doc, bbox=[0, 0, 1, 1]).status_code == 409
    assert client.get(f"/api/v1/transcription-requests/{job['id']}").json() == job
    assert client.get(f"/api/v1/documents/{doc['id']}/transcription-requests").json() == [job]
    assert manual(client, doc, ai_request_id=job["id"], reason="").status_code == 422
    region = manual(
        client,
        doc,
        ai_request_id=job["id"],
        reason="Corrected the proposed value against the original.",
    )
    assert region.status_code == 201, region.text
    assert region.json()["text"] == "2.18" and region.json()["ai_request_id"] == job["id"]
    assert session.scalar(select(TranscriptionRequest)).proposal["text"] == wire()["text"]


@pytest.mark.parametrize(
    "status,value", [("ambiguous", "2.[unclear]"), ("illegible", ""), ("crossed_out", "2.18")]
)
def test_uncertain_transcriptions_cannot_be_promoted_to_answered_by_mapping(context, status, value):
    client, doc, _ = context
    response = manual(client, doc, status=status, text=value)
    assert response.status_code == 201, response.text
    assert mapping(client, doc, response.json(), status="answered").status_code == 422
    result = mapping(client, doc, response.json(), status=status)
    assert result.status_code == 201, result.text
    identifier = result.json()["id"]
    run(client, identifier)
    grades = client.get(f"/api/v1/submissions/{identifier}/grades").json()
    assert next(q for q in grades["questions"] if q["question_id"] == "Q2")["points"] is None


def test_ai_uncertainty_is_explicit_and_not_an_answered_guess(context, monkeypatch):
    client, doc, _ = context
    value = wire(value="SE = [unclear]")
    value["uncertainties"] = [
        {"quote": "[unclear]", "description": "Digit cannot be distinguished."}
    ]
    sdk(monkeypatch, value)
    job = ai(client, doc).json()
    assert job["proposal"]["status"] == "ambiguous"
    assert (
        manual(
            client,
            doc,
            ai_request_id=job["id"],
            text="SE = [unclear]",
            reason="Compared the source",
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"bbox": [-0.1, 0, 1, 1]},
        {"bbox": [0.7, 0.1, 0.2, 0.4]},
        {"bbox": [0, 0, 1, 2]},
        {"page": 99},
        {"question_id": "unknown"},
        {"reviewed": False},
        {"status": "answered", "text": ""},
        {"status": "blank", "text": "writing"},
        {"status": "missing"},
        {"text": "[unclear]"},
    ],
)
def test_manual_transcription_validation(context, changes):
    client, doc, _ = context
    assert manual(client, doc, **changes).status_code == 422


def test_region_and_proposal_tenant_question_document_scope(context, monkeypatch):
    client, doc, _ = context
    calls = sdk(monkeypatch)
    job = ai(client, doc).json()
    second = upload_pdf(client, make_pdf(image_only=True), key="second").json()
    assert manual(client, second, ai_request_id=job["id"], reason="Verified").status_code == 422
    assert (
        manual(
            client, doc, ai_request_id=job["id"], question_id="Q1", reason="Verified"
        ).status_code
        == 422
    )
    region = manual(client, doc).json()
    assert mapping(client, second, region).status_code == 422
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), uuid4())
    try:
        assert ai(client, doc).status_code == 404
        assert manual(client, doc).status_code == 404
        assert client.get(f"/api/v1/transcription-requests/{job['id']}/crop").status_code == 404
        assert client.get(f"/api/v1/transcription-requests/{job['id']}").status_code == 404
        assert client.get(f"/api/v1/documents/{doc['id']}/transcriptions").status_code == 404
    finally:
        app.dependency_overrides.pop(get_actor)
    assert len(calls) == 1


def test_vision_kill_switch_consents_budget_and_uncertain_hold(context, monkeypatch):
    client, doc, settings = context
    calls = sdk(monkeypatch, timeout=True)
    monkeypatch.setattr(
        workflow,
        "get_settings",
        lambda: settings.model_copy(update={"vision_transcription_enabled": False}),
    )
    assert ai(client, doc).status_code == 409
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    assert ai(client, doc, allow_live=False).status_code == 422
    assert ai(client, doc, content_authorized=False).status_code == 422
    assert ai(client, doc, spend_cap_usd="6").status_code == 422
    preflight = ai(client, doc, spend_cap_usd="0.000001", idempotency_key="small-cap").json()
    assert (
        preflight["error_code"] == "BUDGET_LIMIT"
        and preflight["provider_call_count"] == 0
        and not calls
    )
    job = ai(client, doc).json()
    assert job["status"] == "FAILED" and job["error_code"] == "PROVIDER_TIMEOUT"
    assert job["actual_cost_usd"] is None and Decimal(job["reserved_cost_usd"]) > 0
    assert ai(client, doc).json()["id"] == job["id"] and len(calls) == 1
    hold = Decimal(job["reserved_cost_usd"])
    monkeypatch.setattr(
        workflow, "get_settings", lambda: settings.model_copy(update={"monthly_budget_usd": hold})
    )
    blocked = ai(client, doc, idempotency_key="other").json()
    assert blocked["error_code"] == "BUDGET_LIMIT" and len(calls) == 1


@pytest.mark.parametrize(
    "mutation",
    [
        lambda w: w.update(region_id="other"),
        lambda w: w.update(points="4"),
        lambda w: w.update(text="", status="answered"),
        lambda w: w.update(status="blank", text="writing"),
        lambda w: w.update(uncertainties=[{"quote": "invented", "description": "Unclear"}]),
    ],
)
def test_invalid_vision_output_retains_known_charge(context, monkeypatch, mutation):
    client, doc, _ = context
    value = wire()
    mutation(value)
    calls = sdk(monkeypatch, value)
    job = ai(client, doc).json()
    assert job["error_code"] == "INVALID_PROVIDER_OUTPUT" and job["proposal"] is None
    assert Decimal(job["actual_cost_usd"]) > 0 and len(calls) == 1


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_crop_is_aligned_to_displayed_original_on_rotated_pages(tmp_path, rotation):
    settings = get_settings().model_copy(update={"storage_root": tmp_path})
    raw = make_pdf(["VISIBLE SOURCE"], rotation=rotation)
    extracted = pdf_parser.run_pdf_worker(raw, settings)
    box = extracted["pages"][0]["lines"][0]["bbox"]
    crop = pdf_parser.run_pdf_worker(
        raw,
        settings,
        page=1,
        bbox=[
            max(0, box[0] - 0.01),
            max(0, box[1] - 0.01),
            min(1, box[2] + 0.01),
            min(1, box[3] + 0.01),
        ],
    )
    with pymupdf.open(stream=base64.b64decode(crop["png"]), filetype="png") as image:
        pixmap = image[0].get_pixmap()
        assert min(pixmap.samples) < 100  # Crop contains actual source ink, not rotated whitespace.
    assert crop["width"] * crop["height"] <= settings.vision_crop_max_pixels * 1.01
    assert image_token_bound(load_vision_price("gpt-5.4-mini"), crop["width"], crop["height"]) > 0


def test_confirmed_transcription_can_feed_the_text_math_grader(context, monkeypatch):
    client, _, _ = context
    assignment = new_assignment(client)
    rubric = client.post(
        f"/api/v1/assignments/{assignment}/rubrics",
        json={"max_points": "4", "questions": [question().model_dump(mode="json")]},
    ).json()
    approved = client.post(
        f"/api/v1/rubrics/{rubric['id']}/approve", json={"expected_revision": rubric["revision"]}
    )
    assert approved.status_code == 200, approved.text
    doc = client.post(
        f"/api/v1/assignments/{assignment}/documents",
        content=make_pdf(image_only=True),
        headers={"Content-Type": "application/pdf", "Idempotency-Key": "math"},
    ).json()
    region = manual(client, doc, question_id="Q1", text="SE = 4/sqrt(16) = 1.").json()
    submission = mapping(client, doc, region).json()
    calls = mock_sdk(monkeypatch, response_body(grade_wire()))
    result = client.post(
        f"/api/v1/assignments/{assignment}/runs",
        json={
            "rubric_version_id": rubric["id"],
            "submission_ids": [submission["id"]],
            "idempotency_key": "math-grade",
            "provider": "openai",
            "allow_live": True,
            "content_authorized": True,
            "spend_cap_usd": "1",
        },
    )
    assert result.status_code == 202, result.text
    assert len(calls) == 1 and result.json()["status"] == "COMPLETED"
    grades = client.get(f"/api/v1/submissions/{submission['id']}/grades").json()
    assert grades["total"] == "4.00" and grades["status"] == "REVIEW_REQUIRED"
    assert grades["questions"][0]["criteria"][0]["evidence"][0]["bbox"] == BOX


def test_vision_result_survives_completion_transaction_failure(context, session, monkeypatch):
    client, doc, _ = context
    calls = sdk(monkeypatch)
    original = workflow.audit

    def fail(session, actor, action, *args, **kwargs):
        if action == "transcription.proposed":
            raise RuntimeError("Synthetic persistence failure")
        return original(session, actor, action, *args, **kwargs)

    monkeypatch.setattr(workflow, "audit", fail)
    with pytest.raises(RuntimeError, match="persistence failure"):
        ai(client, doc)
    session.rollback()
    row = session.scalar(select(TranscriptionRequest))
    restored = client.get(f"/api/v1/transcription-requests/{row.id}").json()
    assert restored["status"] == "RECOVERABLE" and restored["proposal"] is not None
    assert ai(client, doc).json()["status"] == "RECOVERABLE" and len(calls) == 1


def test_postgres_transcription_workflow_and_guards(monkeypatch, tmp_path):
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("Disposable PostgreSQL not configured")
    from sqlalchemy import create_engine

    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    settings = live_settings(tmp_path).model_copy(update={"vision_transcription_enabled": True})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    calls = sdk(monkeypatch)
    try:
        with Session(engine) as session:
            seed(session)
            app.dependency_overrides[get_session] = lambda: session
            with TestClient(app) as client:
                assignment = new_assignment(client)
                rubric = client.post(
                    f"/api/v1/assignments/{assignment}/rubrics",
                    json={"max_points": "4", "questions": [question().model_dump(mode="json")]},
                ).json()
                client.post(
                    f"/api/v1/rubrics/{rubric['id']}/approve",
                    json={"expected_revision": rubric["revision"]},
                )
                doc = client.post(
                    f"/api/v1/assignments/{assignment}/documents",
                    content=make_pdf(image_only=True),
                    headers={
                        "Content-Type": "application/pdf",
                        "Idempotency-Key": "pg-transcription",
                    },
                ).json()
                job = ai(client, doc, question_id="Q1").json()
                assert job["status"] == "COMPLETED" and len(calls) == 1
                region = manual(
                    client,
                    doc,
                    question_id="Q1",
                    ai_request_id=job["id"],
                    reason="Checked the source",
                ).json()
                assert mapping(client, doc, region).status_code == 201
                for sql in (
                    "UPDATE confirmed_transcriptions SET text='changed'",
                    "DELETE FROM confirmed_transcriptions",
                    "UPDATE transcription_requests SET model='changed'",
                    "UPDATE provider_calls SET transcription_request_id=NULL "
                    "WHERE transcription_request_id IS NOT NULL",
                ):
                    with pytest.raises(IntegrityError):
                        session.execute(text(sql))
                    session.rollback()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
