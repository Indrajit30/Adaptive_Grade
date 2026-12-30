"""Synthetic images stay in memory or temporary test storage; no provider requests."""

import hashlib
import struct
import zlib
from uuid import UUID, uuid4

import pymupdf
import pytest
from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.main import app
from backend.app.models import DocumentUpload, File, ProviderCall, Submission
from backend.app.seed import ASSIGNMENT_ID, RUBRIC_ID
from backend.app.services import backup_archive as codec
from backend.app.services import backups, pdf_parser, workflow
from backend.app.services.workflow import WorkflowError
from backend.tests.test_backups import actor, configure, create_backup, target_engine
from backend.tests.test_documents import confirmation, upload_pdf
from backend.tests.test_documents import pdf_client as pdf_client
from backend.tests.test_grading_queue import process
from backend.tests.test_transcriptions import BOX, manual, mapping
from backend.tests.test_workflow import approve, run


def make_image(fmt="png"):
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=200)
        page.draw_rect(pymupdf.Rect(30, 20, 180, 80), color=(0, 0, 0), fill=(0, 0, 0))
        return page.get_pixmap().tobytes(fmt)


@pytest.mark.parametrize(
    "fmt,mime,suffix", [("png", "image/png", "png"), ("jpeg", "image/jpeg", "jpg")]
)
def test_image_mapping_transcription_grading_and_exact_original(
    pdf_client, session, fmt, mime, suffix
):
    approve(pdf_client)
    raw = make_image(fmt)
    response = upload_pdf(pdf_client, raw, mime=mime)
    assert response.status_code == 201, response.text
    doc = response.json()
    assert doc["source_mime"] == mime and doc["sha256"] == hashlib.sha256(raw).hexdigest()
    assert doc["state"] == "MAPPING_REQUIRED" and not doc["vision_enabled"]
    assert session.scalar(select(func.count()).select_from(Submission)) == 0
    assert "NO_EXTRACTABLE_TEXT" in doc["extraction"]["flags"]
    assert "CHECK_IMAGE_ORIENTATION" in doc["extraction"]["flags"]
    assert len(doc["extraction"]["pages"]) == 1
    assert all(a["status"] == "ambiguous" for a in doc["suggested_answers"])
    assert "HANDWRITING_RECOGNITION_REQUIRED" in doc["mapping_flags"]
    assert upload_pdf(pdf_client, raw, mime=mime).json()["id"] == doc["id"]
    assert (
        upload_pdf(
            pdf_client,
            make_image("jpeg" if fmt == "png" else "png"),
            mime="image/jpeg" if fmt == "png" else "image/png",
        ).status_code
        == 409
    )
    download = pdf_client.get(f"/api/v1/documents/{doc['id']}/source")
    assert download.content == raw and download.headers["content-type"] == mime
    assert download.headers["content-disposition"].endswith(f'.{suffix}"')
    assert download.headers["cache-control"] == "private, no-store"
    assert pdf_client.get(f"/api/v1/documents/{doc['id']}/pages/2/preview").status_code == 404
    preview = pdf_client.get(f"/api/v1/documents/{doc['id']}/pages/1/preview")
    pixmap = pymupdf.Pixmap(preview.content)
    assert (
        pixmap.width > pixmap.height
        and pixmap.width * pixmap.height <= workflow.get_settings().pdf_preview_max_pixels * 1.01
    )
    crop = pdf_parser.run_document_worker(raw, workflow.get_settings(), page=1, bbox=BOX)
    assert crop["bbox"] == BOX and crop["width"] > 0
    region = manual(pdf_client, doc)
    assert region.status_code == 201, region.text
    saved = mapping(pdf_client, doc, region.json())
    assert saved.status_code == 201, saved.text
    identifier = saved.json()["id"]
    assert run(pdf_client, identifier).status_code == 202
    grades = pdf_client.get(f"/api/v1/submissions/{identifier}/grades").json()
    numeric = next(q for q in grades["questions"] if q["question_id"] == "Q2")
    assert numeric["points"] == "3.00" and numeric["state"] == "NEEDS_REVIEW"
    assert numeric["source"]["kind"] == "image"
    evidence = numeric["criteria"][0]["evidence"][0]
    assert evidence["sha256"] == doc["sha256"] and evidence["bbox"] == BOX
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0
    assert pdf_client.get(f"/api/v1/submissions/{identifier}/source").content == raw
    assert (
        pdf_client.get(f"/api/v1/submissions/{identifier}/pages/1/preview").content
        == preview.content
    )
    assert manual(pdf_client, doc, idempotency_key="after-confirm").status_code == 409
    # Even a confirmed image must fail integrity checks if the stored source changes.
    file = session.get(File, session.get(DocumentUpload, UUID(doc["id"])).file_id)
    (workflow.get_settings().storage_root / file.storage_key).write_bytes(b"changed")
    assert pdf_client.get(f"/api/v1/documents/{doc['id']}/source").status_code == 409


@pytest.mark.parametrize(
    "case",
    [
        "mime_mismatch",
        "unsupported",
        "truncated_png",
        "truncated_jpeg",
        "bad_crc",
        "pixels",
        "dimensions",
        "animated",
        "oversized",
    ],
)
def test_invalid_images_leave_no_source_records(pdf_client, session, monkeypatch, case):
    approve(pdf_client)
    raw, mime = make_image(), "image/png"
    if case == "mime_mismatch":
        mime = "image/jpeg"
    elif case == "unsupported":
        raw, mime = b"GIF89a", "image/gif"
    elif case == "truncated_png":
        raw = raw[:40]
    elif case == "truncated_jpeg":
        raw, mime = make_image("jpeg")[:-2], "image/jpeg"
    elif case == "bad_crc":
        raw = raw[:29] + bytes([raw[29] ^ 1]) + raw[30:]
    elif case == "dimensions":
        payload = struct.pack(">II", 20001, 1) + raw[24:29]
        raw = raw[:16] + payload + struct.pack(">I", zlib.crc32(b"IHDR" + payload)) + raw[33:]
    elif case == "animated":
        payload = struct.pack(">II", 1, 0)
        chunk = (
            struct.pack(">I", len(payload))
            + b"acTL"
            + payload
            + struct.pack(">I", zlib.crc32(b"acTL" + payload))
        )
        raw = raw[:33] + chunk + raw[33:]
    else:
        settings = workflow.get_settings().model_copy(
            update={"image_max_pixels": 10000} if case == "pixels" else {"max_upload_bytes": 20}
        )
        monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    response = upload_pdf(pdf_client, raw, mime=mime)
    assert response.status_code == (
        415 if case in {"mime_mismatch", "unsupported"} else 413 if case == "oversized" else 422
    ), response.text
    assert session.scalar(select(func.count()).select_from(File)) == 0
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 0


def test_images_require_approved_rubric_page_review_and_tenant_access(pdf_client, session):
    raw = make_image()
    assert upload_pdf(pdf_client, raw, mime="image/png").status_code == 409
    approve(pdf_client)
    doc = upload_pdf(pdf_client, raw, mime="image/png").json()
    payload = confirmation(doc)
    payload["page_reviews"] = []
    assert (
        pdf_client.post(f"/api/v1/documents/{doc['id']}/confirm", json=payload).status_code == 422
    )
    assert session.scalar(select(func.count()).select_from(Submission)) == 0
    app.dependency_overrides[get_actor] = lambda: Actor(
        uuid4(), workflow.get_settings().dev_user_id
    )
    for suffix in ["", "/source", "/pages/1/preview", "/transcriptions"]:
        assert pdf_client.get(f"/api/v1/documents/{doc['id']}{suffix}").status_code == 404
    assert upload_pdf(pdf_client, raw, mime="image/png").status_code == 404


def test_marking_scheme_parser_stays_pdf_only():
    with pytest.raises(WorkflowError, match="declared format"):
        pdf_parser.run_pdf_worker(make_image(), workflow.get_settings())


def test_image_background_grading_backup_and_recovery(pdf_client, session, monkeypatch, tmp_path):
    settings = configure(monkeypatch, tmp_path)
    approve(pdf_client)
    raw = make_image()
    doc = upload_pdf(pdf_client, raw, mime="image/png").json()
    region = manual(pdf_client, doc).json()
    saved = mapping(pdf_client, doc, region)
    assert saved.status_code == 201, saved.text
    identifier = saved.json()["id"]
    response = pdf_client.post(
        f"/api/v1/assignments/{ASSIGNMENT_ID}/runs",
        json={
            "execution_mode": "background",
            "rubric_version_id": str(RUBRIC_ID),
            "submission_ids": [identifier],
            "idempotency_key": "image-background",
        },
    )
    assert response.status_code == 202, response.text
    assert process(session)
    grades = pdf_client.get(f"/api/v1/submissions/{identifier}/grades").json()
    assert grades["status"] == "REVIEW_REQUIRED"
    backup = create_backup(pdf_client)
    source, _ = backups.backup_path(settings, actor(), UUID(backup["id"]))
    target = target_engine(tmp_path)
    try:
        storage = tmp_path / "restored-images"
        codec.restore_archive(target, storage, source, settings, actor())
        with target.connect() as connection:
            files = connection.execute(select(File.__table__)).mappings().all()
            original = next(
                f for f in files if f["mime"] == "image/png" and f["sha256"] == doc["sha256"]
            )
            assert (storage / original["storage_key"]).read_bytes() == raw
            source_rows = list(codec.table_records(session.connection(), DocumentUpload.__table__))
            assert source_rows == list(codec.table_records(connection, DocumentUpload.__table__))
    finally:
        target.dispose()


def test_exif_orientation_preview_and_crop_share_the_same_coordinates():
    import base64

    raw = make_image("jpeg")
    exif = (
        b"Exif\0\0II"
        + struct.pack("<HIH", 42, 8, 1)
        + struct.pack("<HHI", 274, 3, 1)
        + struct.pack("<H", 6)
        + b"\0" * 6
    )
    raw = raw[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + raw[2:]
    settings = workflow.get_settings()
    doc = pdf_parser.run_document_worker(raw, settings)
    page = doc["pages"][0]
    assert page["height"] > page["width"]
    preview = pymupdf.Pixmap(pdf_parser.run_document_worker(raw, settings, page=1))
    assert preview.height > preview.width
    # The original dark rectangle rotates clockwise with EXIF orientation 6.
    crop = pdf_parser.run_document_worker(raw, settings, page=1, bbox=[0.62, 0.12, 0.88, 0.58])
    pixmap = pymupdf.Pixmap(base64.b64decode(crop["png"]))
    assert sum(pixmap.samples) / len(pixmap.samples) < 12
