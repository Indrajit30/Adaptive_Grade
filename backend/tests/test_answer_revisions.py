from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.main import app
from backend.app.models import (
    AnswerSegment,
    ConfirmedTranscription,
    DocumentUpload,
    ProviderCall,
    Run,
)
from backend.app.seed import RUBRIC_ID
from backend.app.services import reading_suggestions
from backend.tests.test_documents import confirmation
from backend.tests.test_transcriptions import ai, manual, mapping, sdk, wire
from backend.tests.test_transcriptions import context as context
from backend.tests.test_workflow import run


def legacy_paper(client, doc, monkeypatch):
    # Reproduce the pre-fix handoff that allowed OCR drafts to be omitted from a submission.
    with monkeypatch.context() as patch:
        patch.setattr(reading_suggestions, "current", lambda *_args: ([], []))
        payload = confirmation(doc)
        payload["idempotency_key"] = "legacy-confirm"
        response = client.post(f"/api/v1/documents/{doc['id']}/confirm", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_unsaved_reading_cannot_be_silently_submitted_as_an_empty_answer(
    context, session, monkeypatch
):
    client, doc, _ = context
    calls = sdk(monkeypatch)
    ai(client, doc)
    result = client.post(f"/api/v1/documents/{doc['id']}/confirm", json=confirmation(doc))
    assert result.status_code == 422
    assert "Check and save Q2 on page 1" in result.json()["detail"]
    assert session.get(DocumentUpload, UUID(doc["id"])).state == "MAPPING_REQUIRED"
    assert session.scalar(select(func.count()).select_from(ConfirmedTranscription)) == 0
    assert len(calls) == 1


def test_legacy_empty_paper_is_recovered_using_saved_readings_without_mutating_history(
    context, session, monkeypatch
):
    client, doc, _ = context
    calls = sdk(monkeypatch, wire(value="2.18"))
    original = ai(client, doc).json()
    paper_id = legacy_paper(client, doc, monkeypatch)
    graded = run(client, paper_id)
    assert graded.status_code == 202, graded.text
    before = client.get(f"/api/v1/submissions/{paper_id}/grades").json()
    assert before["grading_readiness"]["reason"] == "ANSWER_TEXT_NOT_READY"
    source = session.get(DocumentUpload, UUID(doc["id"]))
    old_extraction, old_confirmation = source.extraction, source.confirmation
    prepared = client.post(
        f"/api/v1/submissions/{paper_id}/answer-revision", json={"idempotency_key": "prepare-1"}
    )
    assert prepared.status_code == 201, prepared.text
    new = prepared.json()
    assert new["id"] != doc["id"] and new["state"] == "MAPPING_REQUIRED"
    assert new["sha256"] == doc["sha256"]
    assert new["rubric_version_id"] == doc["rubric_version_id"]
    assert new["answer_revision_of"] == doc["id"]
    assert new["checked_readings"] == []
    assert len(new["reading_suggestions"]) == 1
    draft = new["reading_suggestions"][0]
    assert draft["document_id"] == new["id"] and draft["id"] != original["id"]
    assert draft["proposal"] == original["proposal"]
    assert draft["crop_metadata"]["operation"] == "saved_reading_copy"
    assert draft["crop_metadata"]["source_request_id"] == original["id"]
    assert Decimal(draft["actual_cost_usd"]) == 0
    assert (
        client.get(f"/api/v1/transcription-requests/{draft['id']}/crop").content
        == client.get(f"/api/v1/transcription-requests/{original['id']}/crop").content
    )
    for key in ("prepare-1", "another-click"):
        assert (
            client.post(
                f"/api/v1/submissions/{paper_id}/answer-revision", json={"idempotency_key": key}
            ).json()["id"]
            == new["id"]
        )
    after = client.get(f"/api/v1/submissions/{paper_id}/grades").json()
    assert after["questions"] == before["questions"]
    assert after["total"] == before["total"]
    assert after["grading_readiness"]["prepared_document_id"] == new["id"]
    session.refresh(source)
    assert source.extraction == old_extraction and source.confirmation == old_confirmation
    assert len(calls) == 1
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 1
    assert session.scalar(select(func.count()).select_from(ConfirmedTranscription)) == 0
    # Reused text still needs explicit human checking on its own new source document.
    rejected = client.post(f"/api/v1/documents/{new['id']}/confirm", json=confirmation(new))
    assert rejected.status_code == 422
    checked = manual(
        client,
        new,
        text="2.18",
        ai_request_id=draft["id"],
        reason="Checked the saved text against the original image",
    ).json()
    fixed = mapping(client, new, checked)
    assert fixed.status_code == 201, fixed.text
    new_paper = fixed.json()["id"]
    assert new_paper != paper_id
    new_segments = session.scalars(
        select(AnswerSegment).where(AnswerSegment.submission_id == UUID(new_paper))
    ).all()
    assert any(s.text == "2.18" and s.answer_status == "answered" for s in new_segments)
    assert client.get(f"/api/v1/submissions/{new_paper}/grades").json()["grading_readiness"] is None
    assert run(client, new_paper, idempotency_key="grade-corrected").status_code == 202
    assert len(calls) == 1  # All extra work was local and the numeric answer uses local rules.


def test_ai_run_with_no_readable_answers_is_rejected_before_creating_a_run(
    context, session, monkeypatch
):
    client, doc, _ = context
    paper = legacy_paper(client, doc, monkeypatch)
    calls = sdk(monkeypatch)
    before = session.scalar(select(func.count()).select_from(Run))
    result = run(
        client,
        paper,
        provider="openai",
        allow_live=True,
        content_authorized=True,
        rubric_version_id=str(RUBRIC_ID),
    )
    assert result.status_code == 409
    assert "No readable answers" in result.json()["detail"]
    assert session.scalar(select(func.count()).select_from(Run)) == before
    assert calls == []


def test_manual_checked_source_becomes_an_unconfirmed_draft_in_an_editable_copy(
    context, monkeypatch
):
    client, doc, _ = context
    checked = manual(client, doc).json()
    response = mapping(client, doc, checked)
    assert response.status_code == 201, response.text
    calls = sdk(monkeypatch)
    prepared = client.post(
        f"/api/v1/submissions/{response.json()['id']}/answer-revision",
        json={"idempotency_key": "manual-copy"},
    )
    assert prepared.status_code == 201, prepared.text
    copy = prepared.json()
    assert copy["checked_readings"] == []
    assert copy["reading_suggestions"][0]["proposal"]["text"] == checked["text"]
    assert copy["reading_suggestions"][0]["crop_metadata"]["source_checked_id"] == checked["id"]
    assert (
        client.get(
            f"/api/v1/transcription-requests/{copy['reading_suggestions'][0]['id']}/crop"
        ).status_code
        == 200
    )
    assert calls == []


def test_answer_revision_is_tenant_scoped_and_key_is_bounded(context, monkeypatch):
    client, doc, _ = context
    paper = legacy_paper(client, doc, monkeypatch)
    assert (
        client.post(
            f"/api/v1/submissions/{paper}/answer-revision", json={"idempotency_key": "x" * 61}
        ).status_code
        == 422
    )
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), uuid4())
    try:
        assert (
            client.post(
                f"/api/v1/submissions/{paper}/answer-revision",
                json={"idempotency_key": "wrong-tenant"},
            ).status_code
            == 404
        )
    finally:
        app.dependency_overrides.pop(get_actor)
