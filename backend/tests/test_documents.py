import copy
import json
import subprocess
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.main import app
from backend.app.models import DocumentUpload, File, Submission
from backend.app.seed import ASSIGNMENT_ID, seed
from backend.app.services import pdf_parser, workflow
from backend.tests.test_workflow import approve, run


def make_pdf(pages=None, *, rotation=0, encrypted=False, image_only=False):
    if pages is None:
        sample = json.loads(Path("fixtures/synthetic/submission.json").read_text())
        pages = ["Q1: B", "Q2: 2.18\nQ3: " + sample["answers"][2]["text"]]
    with pymupdf.open() as document:
        for value in pages:
            page = document.new_page(width=700, height=900)
            if image_only:
                pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 30, 30))
                pixmap.clear_with(128)
                page.insert_image(pymupdf.Rect(70, 70, 250, 250), stream=pixmap.tobytes("png"))
            else:
                page.insert_text((72, 72), value, fontsize=10)
            page.set_rotation(rotation)
        options = (
            {
                "encryption": pymupdf.PDF_ENCRYPT_AES_256,
                "owner_pw": "synthetic-owner",
                "user_pw": "synthetic-password",
            }
            if encrypted
            else {}
        )
        return document.tobytes(**options)


@pytest.fixture
def pdf_client(session, monkeypatch, tmp_path):
    settings = get_settings().model_copy(update={"storage_root": tmp_path / "storage"})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    seed(session)
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def upload_pdf(client, content=None, key="pdf-upload", mime="application/pdf"):
    return client.post(
        f"/api/v1/assignments/{ASSIGNMENT_ID}/documents",
        content=content if content is not None else make_pdf(),
        headers={"Content-Type": mime, "Idempotency-Key": key},
    )


def confirmation(document):
    return {
        "expected_revision": document["revision"],
        "confirmed": True,
        "pseudonym": "pdf-001",
        "idempotency_key": "pdf-confirm",
        "answers": copy.deepcopy(document["suggested_answers"]),
        "page_reviews": [
            {"page": p["number"], "status": "checked"} for p in document["extraction"]["pages"]
        ],
    }


def test_pdf_upload_mapping_grading_and_original_provenance(pdf_client, session):
    approve(pdf_client)
    raw = make_pdf()
    response = upload_pdf(pdf_client, raw)
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["state"] == "MAPPING_REQUIRED"
    assert session.scalar(select(func.count()).select_from(Submission)) == 0
    assert len(pdf_client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}/documents").json()) == 1
    payload = confirmation(document)
    saved = pdf_client.post(f"/api/v1/documents/{document['id']}/confirm", json=payload)
    assert saved.status_code == 201, saved.text
    identifier = saved.json()["id"]
    assert pdf_client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}/documents").json() == []
    assert run(pdf_client, identifier).json()["status"] == "COMPLETED"
    grades = pdf_client.get(f"/api/v1/submissions/{identifier}/grades").json()
    assert grades["questions"][0]["points"] == "2.00"
    assert grades["questions"][1]["points"] == "3.00"
    assert grades["questions"][2]["points"] is None
    evidence = grades["questions"][1]["criteria"][0]["evidence"][0]
    assert evidence["page"] == 2 and evidence["excerpt"] == "2.18"
    assert evidence["sha256"] == document["sha256"]
    assert evidence["text_start"] >= 0 and evidence["text_end"] > evidence["text_start"]
    assert evidence["bbox"] and all(0 <= v <= 1 for v in evidence["bbox"])
    assert grades["questions"][1]["source"]["document_id"] == document["id"]
    downloaded = pdf_client.get(f"/api/v1/submissions/{identifier}/source")
    assert downloaded.content == raw
    assert downloaded.headers["content-disposition"].startswith("attachment;")
    assert downloaded.headers["cache-control"] == "private, no-store"
    preview = pdf_client.get(f"/api/v1/submissions/{identifier}/pages/2/preview")
    assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")
    assert pdf_client.get(f"/api/v1/documents/{document['id']}/pages/99/preview").status_code == 404
    record = session.get(DocumentUpload, UUID(document["id"]))
    assert record.confirmation == payload
    assert (
        pdf_client.post(f"/api/v1/documents/{document['id']}/confirm", json=payload).json()["id"]
        == identifier
    )
    payload["pseudonym"] = "changed"
    assert (
        pdf_client.post(f"/api/v1/documents/{document['id']}/confirm", json=payload).status_code
        == 409
    )


@pytest.mark.parametrize(
    "case",
    [
        "page",
        "offset",
        "reversed",
        "duplicate",
        "missing_question",
        "missing_page_review",
        "not_confirmed",
        "stale",
    ],
)
def test_mapping_validation(pdf_client, case):
    approve(pdf_client)
    document = upload_pdf(pdf_client).json()
    payload = confirmation(document)
    if case == "page":
        payload["answers"][0]["ranges"][0]["page"] = 99
    elif case == "offset":
        payload["answers"][0]["ranges"][0]["end"] = 99999
    elif case == "reversed":
        payload["answers"][0]["ranges"][0].update({"start": 99, "end": 1})
    elif case == "duplicate":
        payload["answers"][1]["question_id"] = "Q1"
    elif case == "missing_question":
        payload["answers"].pop()
    elif case == "missing_page_review":
        payload["page_reviews"].pop()
    elif case == "not_confirmed":
        payload["confirmed"] = False
    elif case == "stale":
        payload["expected_revision"] = 99
    response = pdf_client.post(f"/api/v1/documents/{document['id']}/confirm", json=payload)
    assert response.status_code == (409 if case == "stale" else 422), response.text


@pytest.mark.parametrize(
    "case", ["mime", "magic", "malformed", "encrypted", "page_limit", "oversized"]
)
def test_invalid_pdf_rejected(pdf_client, monkeypatch, case, session):
    approve(pdf_client)
    if case == "mime":
        response = upload_pdf(pdf_client, mime="text/plain")
    elif case == "magic":
        response = upload_pdf(pdf_client, b"not-a-pdf")
    elif case == "malformed":
        response = upload_pdf(pdf_client, b"%PDF-1.7\nmalformed\n%%EOF")
    elif case == "encrypted":
        response = upload_pdf(pdf_client, make_pdf(encrypted=True))
    else:
        settings = workflow.get_settings().model_copy(
            update={
                "max_upload_pages": 1 if case == "page_limit" else 100,
                "max_upload_bytes": 100 if case == "oversized" else 20 * 1024**2,
            }
        )
        monkeypatch.setattr(workflow, "get_settings", lambda: settings)
        response = upload_pdf(pdf_client)
    assert response.status_code == (
        415 if case in {"mime", "magic"} else 413 if case == "oversized" else 422
    ), response.text
    assert session.scalar(select(func.count()).select_from(File)) == 0


def test_image_only_pdf_keeps_illegible_marks_unresolved(pdf_client):
    approve(pdf_client)
    document = upload_pdf(pdf_client, make_pdf([""], image_only=True)).json()
    assert "NO_EXTRACTABLE_TEXT" in document["extraction"]["flags"]
    assert "IMAGE_CONTENT_PRESENT" in document["extraction"]["flags"]
    assert all(answer["status"] == "ambiguous" for answer in document["suggested_answers"])
    assert "HANDWRITING_RECOGNITION_REQUIRED" in document["mapping_flags"]
    payload = confirmation(document)
    for answer in payload["answers"]:
        answer["status"] = "illegible"
        answer["ranges"] = [{"page": 1, "start": 0, "end": 0}]
    identifier = pdf_client.post(
        f"/api/v1/documents/{document['id']}/confirm", json=payload
    ).json()["id"]
    assert run(pdf_client, identifier).json()["status"] == "COMPLETED"
    grades = pdf_client.get(f"/api/v1/submissions/{identifier}/grades").json()
    assert grades["total"] is None and all(q["points"] is None for q in grades["questions"])
    assert grades["status"] == "REVIEW_REQUIRED"


def test_remaining_page_review_flags_even_correct_numeric_answers(pdf_client):
    approve(pdf_client)
    document = upload_pdf(pdf_client).json()
    payload = confirmation(document)
    payload["page_reviews"][1]["status"] = "needs_review"
    identifier = pdf_client.post(
        f"/api/v1/documents/{document['id']}/confirm", json=payload
    ).json()["id"]
    run(pdf_client, identifier)
    grades = pdf_client.get(f"/api/v1/submissions/{identifier}/grades").json()
    assert grades["questions"][0]["points"] == "2.00"
    assert grades["questions"][0]["review"] is not None
    assert "SOURCE_PAGE_REVIEW_REQUIRED" in grades["questions"][0]["review"]["reason"]
    assert (
        pdf_client.post(
            f"/api/v1/submissions/{identifier}/approve",
            json={"expected_revision": grades["revision"]},
        ).status_code
        == 409
    )


def test_pdf_scope_and_upload_idempotency(pdf_client):
    approve(pdf_client)
    raw = make_pdf()
    first = upload_pdf(pdf_client, raw).json()
    assert upload_pdf(pdf_client, raw).json()["id"] == first["id"]
    assert upload_pdf(pdf_client, make_pdf(["Q1: A"])).status_code == 409
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), get_settings().dev_user_id)
    for suffix in ["", "/pages/1/preview", "/source"]:
        assert pdf_client.get(f"/api/v1/documents/{first['id']}{suffix}").status_code == 404
    assert upload_pdf(pdf_client, raw).status_code == 404


def test_rotation_boxes_align_with_original_page_pixels(pdf_client):
    approve(pdf_client)
    document = upload_pdf(pdf_client, make_pdf(["Q1: B"], rotation=90)).json()
    page = document["extraction"]["pages"][0]
    assert page["rotation"] == 90 and page["width"] > page["height"]
    preview = pdf_client.get(f"/api/v1/documents/{document['id']}/pages/1/preview")
    pixmap = pymupdf.Pixmap(preview.content)
    box = page["lines"][0]["bbox"]
    left, top, right, bottom = box
    data, dark, inside = pixmap.samples, 0, 0
    for y in range(pixmap.height):
        for x in range(pixmap.width):
            offset = (y * pixmap.width + x) * pixmap.n
            if min(data[offset : offset + 3]) < 180:
                dark += 1
                inside += left <= x / pixmap.width <= right and top <= y / pixmap.height <= bottom
    assert dark > 0 and inside / dark > 0.95
    assert pixmap.width * pixmap.height <= workflow.get_settings().pdf_preview_max_pixels * 1.01


def test_document_history_and_source_integrity(pdf_client, session):
    approve(pdf_client)
    document = upload_pdf(pdf_client).json()
    with pytest.raises(IntegrityError):
        session.execute(text("UPDATE document_uploads SET extraction = '{}'"))
    session.rollback()
    record = session.scalar(select(DocumentUpload))
    file = session.get(File, record.file_id)
    path = workflow.get_settings().storage_root / file.storage_key
    path.write_bytes(b"changed source")
    assert pdf_client.get(f"/api/v1/documents/{document['id']}/pages/1/preview").status_code == 409
    assert (
        pdf_client.post(
            f"/api/v1/documents/{document['id']}/confirm", json=confirmation(document)
        ).status_code
        == 409
    )


def test_pdf_timeout_is_controlled(pdf_client, monkeypatch):
    approve(pdf_client)

    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired("synthetic worker", 1)

    monkeypatch.setattr(pdf_parser.subprocess, "run", timed_out)
    result = upload_pdf(pdf_client)
    assert result.status_code == 422 and "timed out" in result.text


def test_unknown_and_reordered_question_headings_are_flagged(pdf_client):
    approve(pdf_client)
    document = upload_pdf(pdf_client, make_pdf(["Q2: 2.18\nQ99: unknown", "Q1: B"])).json()
    assert "UNKNOWN_QUESTION_HEADING" in document["mapping_flags"]
    assert "QUESTION_ORDER_REQUIRES_CHECK" in document["mapping_flags"]


def test_numeric_answer_lines_are_not_confused_with_numeric_question_labels(pdf_client):
    approve(pdf_client)
    document = upload_pdf(pdf_client, make_pdf(["1. B\n2.\n2.18\n3. explanation"])).json()
    q2 = document["suggested_answers"][1]
    page = document["extraction"]["pages"][0]
    text = "\n".join(page["text"][r["start"] : r["end"]] for r in q2["ranges"])
    assert text == "2.18"
    assert "UNKNOWN_QUESTION_HEADING" not in document["mapping_flags"]
