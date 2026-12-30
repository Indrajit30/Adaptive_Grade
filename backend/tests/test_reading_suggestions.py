from uuid import uuid4

from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.main import app
from backend.app.models import ConfirmedTranscription, ProviderCall
from backend.app.seed import ASSIGNMENT_ID
from backend.tests.test_documents import make_pdf, upload_pdf
from backend.tests.test_transcriptions import BOX, ai, manual, sdk
from backend.tests.test_transcriptions import context as context


def test_saved_readings_are_visible_without_becoming_confirmed_mappings(
    context, session, monkeypatch
):
    client, doc, _settings = context
    calls = sdk(monkeypatch)
    request = ai(client, doc).json()
    before = session.scalar(select(func.count()).select_from(ProviderCall))
    response = client.get(f"/api/v1/documents/{doc['id']}")
    draft = response.json()
    assert [r["id"] for r in draft["reading_suggestions"]] == [request["id"]]
    assert draft["suggested_answers"][1]["status"] == "ambiguous"
    assert draft["checked_readings"] == []
    assert session.scalar(select(func.count()).select_from(ConfirmedTranscription)) == 0
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == before
    assert len(calls) == 1
    assert response.headers["cache-control"] == "private, no-store"
    saved = manual(
        client,
        doc,
        question_id="Q2",
        bbox=BOX,
        text="SE = 4/sqrt(16) = 1.",
        ai_request_id=request["id"],
        reason="Checked against the original region",
    ).json()
    reread = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert reread["checked_readings"][0]["id"] == saved["id"]
    assert len(calls) == 1


def test_identical_upload_offers_original_readings_without_copying_or_charging(
    context, monkeypatch
):
    client, doc, _settings = context
    calls = sdk(monkeypatch)
    ai(client, doc)
    raw = client.get(f"/api/v1/documents/{doc['id']}/source").content
    duplicate = upload_pdf(client, raw, key="identical-copy").json()
    assert duplicate["reading_suggestions"] == []
    assert duplicate["identical_read_upload"] == {"document_id": doc["id"], "reading_count": 1}
    assert duplicate["checked_readings"] == []
    assert len(calls) == 1
    changed = upload_pdf(
        client, make_pdf(image_only=True, rotation=90), key="different-source"
    ).json()
    assert changed["identical_read_upload"] is None
    rows = client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}/documents").json()
    assert next(row for row in rows if row["id"] == doc["id"])["saved_readings"] == 1
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), uuid4())
    try:
        assert client.get(f"/api/v1/documents/{duplicate['id']}").status_code == 404
    finally:
        app.dependency_overrides.pop(get_actor)


def test_newer_encompassing_reading_does_not_duplicate_older_partial_crop(context, monkeypatch):
    client, doc, _settings = context
    calls = sdk(monkeypatch)
    old = ai(client, doc).json()
    broad = ai(client, doc, bbox=[0.05, 0.05, 0.95, 0.95], idempotency_key="broader-region").json()
    view = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert [r["id"] for r in view["reading_suggestions"]] == [broad["id"]]
    assert len(client.get(f"/api/v1/documents/{doc['id']}/transcription-requests").json()) == 2
    assert old["id"] != broad["id"] and len(calls) == 2


def test_identical_file_with_different_pinned_rubric_does_not_reuse_readings(context, monkeypatch):
    import json
    from pathlib import Path

    client, doc, _settings = context
    calls = sdk(monkeypatch)
    ai(client, doc)
    raw = client.get(f"/api/v1/documents/{doc['id']}/source").content
    rubric = json.loads(Path("fixtures/synthetic/rubric.json").read_text())
    draft = client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/rubrics", json=rubric)
    assert draft.status_code == 201, draft.text
    value = draft.json()
    approved = client.post(
        f"/api/v1/rubrics/{value['id']}/approve", json={"expected_revision": value["revision"]}
    )
    assert approved.status_code == 200, approved.text
    copied = upload_pdf(client, raw, key="same-file-new-rubric").json()
    assert copied["rubric_version_id"] != doc["rubric_version_id"]
    assert copied["identical_read_upload"] is None
    assert len(calls) == 1


def test_partial_copy_offers_missing_question_readings_without_copying_or_charging(
    context, monkeypatch
):
    client, doc, _ = context
    calls = sdk(monkeypatch)
    ai(client, doc, question_id="Q1", page=1, idempotency_key="q1-first")
    ai(client, doc, question_id="Q1", page=2, idempotency_key="q1-continuation")
    ai(client, doc, question_id="Q2", page=1, idempotency_key="q2-original")
    raw = client.get(f"/api/v1/documents/{doc['id']}/source").content
    copied = upload_pdf(client, raw, key="partly-read-copy").json()
    current = ai(client, copied, question_id="Q2", page=1, idempotency_key="q2-copy").json()
    before = len(calls)
    result = client.get(f"/api/v1/documents/{copied['id']}").json()
    assert result["identical_read_upload"] == {
        "document_id": doc["id"],
        "reading_count": 3,
        "additional_answers": [{"question_id": "Q1", "page": 1}, {"question_id": "Q1", "page": 2}],
    }
    assert [r["id"] for r in result["reading_suggestions"]] == [current["id"]]
    assert result["checked_readings"] == []
    assert client.get(f"/api/v1/documents/{doc['id']}").json()["identical_read_upload"] is None
    assert len(calls) == before
