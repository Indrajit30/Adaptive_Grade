"""Offline scan layout, immutable origins, geometry and existing review gates."""

import base64
import copy
from uuid import UUID, uuid4

import pymupdf
import pytest
from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.domain.documents import original_bbox
from backend.app.main import app
from backend.app.models import DocumentUpload, File, ProviderCall, Submission
from backend.app.seed import ASSIGNMENT_ID, RUBRIC_ID
from backend.app.services import backup_archive as codec
from backend.app.services import backups, documents, pdf_parser, workflow
from backend.tests.test_backups import actor, configure, create_backup, target_engine
from backend.tests.test_documents import confirmation, make_pdf, upload_pdf
from backend.tests.test_documents import pdf_client as pdf_client
from backend.tests.test_grading_queue import process
from backend.tests.test_image_documents import make_image
from backend.tests.test_transcriptions import manual, mapping
from backend.tests.test_workflow import approve


def prepare(client, pages, key="layout", assignment_id=ASSIGNMENT_ID):
    return client.post(
        f"/api/v1/assignments/{assignment_id}/prepared-documents",
        json={
            "idempotency_key": key,
            "pages": pages,
        },
    )


def plan(doc, rotation=0):
    return [
        {"document_id": doc["id"], "page": p["number"], "rotation": rotation}
        for p in doc["extraction"]["pages"]
    ]


def test_reorder_rotate_and_replay_keep_originals_and_saved_mapping_immutable(pdf_client, session):
    approve(pdf_client)
    raw = make_pdf(["Q2: 2.18", "Q1: B"])
    doc = upload_pdf(pdf_client, raw).json()
    # A saved original transcription cannot migrate silently onto a changed layout.
    original_transcription = manual(pdf_client, doc).json()
    doc = pdf_client.get(f"/api/v1/documents/{doc['id']}").json()
    pages = list(reversed(plan(doc)))
    pages[1]["rotation"] = 90
    response = prepare(pdf_client, pages)
    assert response.status_code == 201, response.text
    prepared = response.json()
    assert prepared["id"] != doc["id"] and prepared["state"] == "MAPPING_REQUIRED"
    assert prepared["checked_readings"] == []
    assert prepared["preparation"]["pages"][0]["page"] == 2
    assert prepared["preparation"]["pages"][1]["rotation"] == 90
    assert prepared["extraction"]["pages"][0]["text"].strip() == "Q1: B"
    assert prepared["extraction"]["pages"][1]["rotation"] == 90
    assert pdf_client.get(f"/api/v1/documents/{doc['id']}/source").content == raw
    assert pdf_client.get(f"/api/v1/documents/{doc['id']}").json() == doc
    assert session.scalar(select(func.count()).select_from(Submission)) == 0
    assert prepare(pdf_client, pages).json()["id"] == prepared["id"]
    assert prepare(pdf_client, plan(doc)).status_code == 409
    payload = confirmation(prepared)
    payload["answers"][1]["transcription_ids"] = [original_transcription["id"]]
    assert (
        pdf_client.post(f"/api/v1/documents/{prepared['id']}/confirm", json=payload).status_code
        == 422
    )
    payload = confirmation(prepared)
    assert (
        pdf_client.post(f"/api/v1/documents/{prepared['id']}/confirm", json=payload).status_code
        == 201
    )
    assert prepare(pdf_client, plan(prepared), key="after-confirm").status_code == 409
    # Original layouts remain independently available; confirmation never edits a source.
    assert pdf_client.get(f"/api/v1/documents/{doc['id']}").json()["state"] == "MAPPING_REQUIRED"
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0


@pytest.mark.parametrize(
    "rotation,box",
    [
        (0, [0.12, 0.12, 0.58, 0.38]),
        (90, [0.62, 0.12, 0.88, 0.58]),
        (180, [0.42, 0.62, 0.88, 0.88]),
        (270, [0.12, 0.42, 0.38, 0.88]),
    ],
)
def test_image_rotations_and_original_highlights_match_pixels(pdf_client, session, rotation, box):
    approve(pdf_client)
    root = upload_pdf(pdf_client, make_image(), mime="image/png").json()
    response = prepare(pdf_client, plan(root, rotation))
    assert response.status_code == 201, response.text
    doc = response.json()
    row = session.get(DocumentUpload, UUID(doc["id"]))
    raw = documents.original_bytes(session, actor(), row)
    crop = pdf_parser.run_document_worker(raw, workflow.get_settings(), page=1, bbox=box)
    pixels = pymupdf.Pixmap(base64.b64decode(crop["png"]))
    assert sum(pixels.samples) / len(pixels.samples) < 12
    region = manual(pdf_client, doc, bbox=box).json()
    saved = mapping(pdf_client, doc, region)
    assert saved.status_code == 201, saved.text
    from backend.app.models import AnswerSegment

    sources = [s.source for s in session.scalars(select(AnswerSegment))]
    source = next(s for s in sources if s.get("transcriptions"))
    ref = source["original_references"][0]
    assert ref["document_id"] == root["id"] and ref["sha256"] == root["sha256"]
    assert ref["bbox"] == original_bbox(box, rotation)
    origin_raw = pdf_client.get(f"/api/v1/documents/{root['id']}/source").content
    original_crop = pdf_parser.run_document_worker(
        origin_raw, workflow.get_settings(), page=1, bbox=ref["bbox"]
    )
    pixels = pymupdf.Pixmap(base64.b64decode(original_crop["png"]))
    assert sum(pixels.samples) / len(pixels.samples) < 12
    assert source["references"][0]["bbox"] == box


def test_multi_image_paper_background_grading_and_backup_recovery(
    pdf_client, session, monkeypatch, tmp_path
):
    settings = configure(monkeypatch, tmp_path)
    approve(pdf_client)
    first = upload_pdf(pdf_client, make_image(), mime="image/png", key="first").json()
    second = upload_pdf(pdf_client, make_image("jpeg"), mime="image/jpeg", key="second").json()
    result = prepare(pdf_client, plan(second, 90) + plan(first, 180))
    assert result.status_code == 201, result.text
    doc = result.json()
    assert len(doc["extraction"]["pages"]) == 2
    assert [p["document_id"] for p in doc["preparation"]["pages"]] == [second["id"], first["id"]]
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
            "idempotency_key": "prepared-run",
        },
    )
    assert response.status_code == 202, response.text
    assert process(session)
    grades = pdf_client.get(f"/api/v1/submissions/{identifier}/grades").json()
    assert grades["status"] == "REVIEW_REQUIRED"
    numeric = next(q for q in grades["questions"] if q["question_id"] == "Q2")
    assert (
        numeric["points"] == "3.00"
        and numeric["source"]["preparation"]["pages"] == doc["preparation"]["pages"]
    )
    assert numeric["source"]["original_references"][0]["document_id"] == second["id"]
    assert pdf_client.get(f"/api/v1/submissions/{identifier}/pages/2/preview").status_code == 200
    backup = create_backup(pdf_client)
    path, _ = backups.backup_path(settings, actor(), UUID(backup["id"]))
    target = target_engine(tmp_path)
    try:
        storage = tmp_path / "restored-scans"
        codec.restore_archive(target, storage, path, settings, actor())
        with target.connect() as after:
            for table in (DocumentUpload.__table__, File.__table__):
                assert list(codec.table_records(session.connection(), table)) == list(
                    codec.table_records(after, table)
                )
            for key in after.scalars(select(File.storage_key)):
                assert (storage / key).read_bytes() == (settings.storage_root / key).read_bytes()
    finally:
        target.dispose()


@pytest.mark.parametrize(
    "case",
    [
        "missing_page",
        "duplicate",
        "outside_page",
        "rotation",
        "unknown_doc",
        "empty",
        "total_pages",
        "bytes",
        "source_tamper",
    ],
)
def test_invalid_layout_writes_no_new_document(pdf_client, session, monkeypatch, case):
    approve(pdf_client)
    doc = upload_pdf(pdf_client, make_pdf(["Q1: B", "Q2: 2.18"])).json()
    pages = plan(doc)
    expected = 422
    if case == "missing_page":
        pages.pop()
    elif case == "duplicate":
        pages[1] = copy.deepcopy(pages[0])
    elif case == "outside_page":
        pages[0]["page"] = 99
    elif case == "rotation":
        pages[0]["rotation"] = 45
    elif case == "unknown_doc":
        pages[0]["document_id"], expected = str(uuid4()), 404
    elif case == "empty":
        pages = []
    elif case == "source_tamper":
        row = session.get(DocumentUpload, UUID(doc["id"]))
        file = session.get(File, row.file_id)
        (workflow.get_settings().storage_root / file.storage_key).write_bytes(b"tampered")
        expected = 409
    else:
        settings = workflow.get_settings().model_copy(
            update={"max_upload_pages": 1}
            if case == "total_pages"
            else {"preparation_max_bytes": 100}
        )
        monkeypatch.setattr(workflow, "get_settings", lambda: settings)
        if case == "bytes":
            expected = 413
    response = prepare(pdf_client, pages)
    assert response.status_code == expected, response.text
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 1
    assert session.scalar(select(func.count()).select_from(File)) == 1


def test_chained_layouts_flatten_to_roots_and_cannot_duplicate_original_pages(pdf_client):
    approve(pdf_client)
    root = upload_pdf(pdf_client, make_image(), mime="image/png").json()
    first = prepare(pdf_client, plan(root, 90)).json()
    second = prepare(pdf_client, plan(first, 180), key="second").json()
    assert second["preparation"]["pages"][0]["document_id"] == root["id"]
    assert second["preparation"]["pages"][0]["rotation"] == 270
    assert prepare(pdf_client, plan(root) + plan(first), key="duplicate-root").status_code == 422


def test_prepared_copy_checks_original_integrity_and_tenant_access(pdf_client, session):
    approve(pdf_client)
    root = upload_pdf(pdf_client, make_image(), mime="image/png").json()
    doc = prepare(pdf_client, plan(root)).json()
    app.dependency_overrides[get_actor] = lambda: Actor(
        uuid4(), workflow.get_settings().dev_user_id
    )
    assert prepare(pdf_client, plan(root), key="wrong-tenant").status_code == 404
    assert pdf_client.get(f"/api/v1/documents/{doc['id']}/source").status_code == 404
    app.dependency_overrides.pop(get_actor)
    row = session.get(DocumentUpload, UUID(root["id"]))
    file = session.get(File, row.file_id)
    (workflow.get_settings().storage_root / file.storage_key).write_bytes(b"changed original")
    for suffix in ["/source", "/pages/1/preview"]:
        assert pdf_client.get(f"/api/v1/documents/{doc['id']}{suffix}").status_code == 409
    assert (
        pdf_client.post(
            f"/api/v1/documents/{doc['id']}/confirm", json=confirmation(doc)
        ).status_code
        == 409
    )


def test_preparation_rejects_different_assignments_rubrics_and_viewers(
    pdf_client, session, rubric_data
):
    from backend.app.models import Membership, User
    from backend.app.seed import COURSE_ID
    from backend.tests.test_rubric_imports import new_assignment

    approve(pdf_client)
    first = upload_pdf(pdf_client).json()
    response = pdf_client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/rubrics", json=rubric_data)
    assert response.status_code == 201, response.text
    rubric = response.json()
    assert (
        pdf_client.post(
            f"/api/v1/rubrics/{rubric['id']}/approve",
            json={"expected_revision": rubric["revision"]},
        ).status_code
        == 200
    )
    second = upload_pdf(pdf_client, key="new-rubric").json()
    assert prepare(pdf_client, plan(first) + plan(second)).status_code == 422
    other = new_assignment(pdf_client, maximum="10")
    assert prepare(pdf_client, plan(first), assignment_id=other).status_code == 422
    user = User(tenant_id=actor().tenant_id, display_name="Synthetic viewer")
    session.add(user)
    session.flush()
    session.add(
        Membership(tenant_id=actor().tenant_id, course_id=COURSE_ID, user_id=user.id, role="viewer")
    )
    session.commit()
    viewer_id = user.id
    app.dependency_overrides[get_actor] = lambda: Actor(actor().tenant_id, viewer_id)
    assert prepare(pdf_client, plan(first), key="viewer").status_code == 404


def test_preparation_bounds_combined_image_pixels_without_saving_a_copy(
    pdf_client, session, monkeypatch
):
    approve(pdf_client)
    first = upload_pdf(pdf_client, make_image(), mime="image/png").json()
    settings = workflow.get_settings().model_copy(update={"preparation_max_image_pixels": 10000})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    response = prepare(pdf_client, plan(first))
    assert response.status_code == 422 and "Combined image pixels" in response.text
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 1


def test_preparation_preserves_annotations_and_existing_page_rotation(pdf_client):
    approve(pdf_client)
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=400)
        page.insert_text((50, 50), "Q1: B")
        annotation = page.add_rect_annot(pymupdf.Rect(30, 60, 100, 120))
        annotation.set_colors(stroke=(1, 0, 0), fill=(1, 0, 0))
        annotation.update()
        page.set_rotation(90)
        raw = document.tobytes()
    original = upload_pdf(pdf_client, raw).json()
    response = prepare(pdf_client, plan(original, 90))
    assert response.status_code == 201, response.text
    doc = response.json()
    prepared = pdf_client.get(f"/api/v1/documents/{doc['id']}/source")
    assert prepared.headers["content-disposition"].endswith('prepared-submission.pdf"')
    with pymupdf.open(stream=prepared.content, filetype="pdf") as document:
        assert document[0].rotation == 180 and document[0].first_annot is not None
    assert doc["preparation"]["pages"][0]["rotation"] == 90
    assert pdf_client.get(f"/api/v1/documents/{original['id']}/source").content == raw


def test_original_changed_during_background_compute_prevents_publication(
    pdf_client, session, monkeypatch
):
    from backend.app.models import Attempt

    approve(pdf_client)
    root = upload_pdf(pdf_client, make_image(), mime="image/png").json()
    doc = prepare(pdf_client, plan(root)).json()
    region = manual(pdf_client, doc).json()
    saved = mapping(pdf_client, doc, region).json()
    response = pdf_client.post(
        f"/api/v1/assignments/{ASSIGNMENT_ID}/runs",
        json={
            "execution_mode": "background",
            "rubric_version_id": str(RUBRIC_ID),
            "submission_ids": [saved["id"]],
            "idempotency_key": "tamper-during-compute",
        },
    )
    assert response.status_code == 202, response.text
    source = session.get(DocumentUpload, UUID(root["id"]))
    file = session.get(File, source.file_id)
    path = workflow.get_settings().storage_root / file.storage_key
    original = workflow.grade_submission

    def changed_after_computation(*args, **kwargs):
        value = original(*args, **kwargs)
        if kwargs.get("prepare_only"):
            path.write_bytes(b"changed after compute")
        return value

    monkeypatch.setattr(workflow, "grade_submission", changed_after_computation)
    assert process(session)
    run = pdf_client.get(f"/api/v1/runs/{response.json()['id']}").json()
    assert run["status"] == "FAILED"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0
