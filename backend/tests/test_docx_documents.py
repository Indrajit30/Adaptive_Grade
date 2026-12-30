"""Synthetic Word packages; no office process or paid provider is required."""

import copy
import hashlib
import io
import zipfile
from uuid import UUID, uuid4
from xml.sax.saxutils import escape

import pymupdf
import pytest
from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.domain.source_formats import DOCX_MIME
from backend.app.main import app
from backend.app.models import DocumentUpload, File, ProviderCall
from backend.app.seed import ASSIGNMENT_ID, RUBRIC_ID
from backend.app.services import backup_archive as codec
from backend.app.services import backups, pdf_parser, workflow
from backend.tests.test_backups import actor, configure, create_backup, target_engine
from backend.tests.test_documents import confirmation, upload_pdf
from backend.tests.test_documents import pdf_client as pdf_client
from backend.tests.test_grading_queue import process
from backend.tests.test_scan_preparation import plan, prepare
from backend.tests.test_workflow import approve

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
BASE = {
    "[Content_Types].xml": """<Types
      xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
      <Override PartName="/word/document.xml"
      ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
      /></Types>""",
    "_rels/.rels": """<Relationships
      xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
      <Relationship Id="rId1"
      Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
      Target="word/document.xml"/></Relationships>""",
}


def make_docx(paragraphs=None, *, body=None, extra=None):
    if paragraphs is None:
        paragraphs = ["Q1: B", "Q2: 2.18", "Q3: The interval estimates the population mean."]
    if body is None:
        body = "".join(
            f'<w:p><w:r><w:t xml:space="preserve">{escape(v)}</w:t></w:r></w:p>' for v in paragraphs
        )
    parts = {
        **BASE,
        "word/document.xml": (
            f'<w:document xmlns:w="{W}"><w:body>{body}<w:sectPr/></w:body></w:document>'
        ),
        **(extra or {}),
    }
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    return stream.getvalue()


def upload_docx(client, raw=None, key="docx-upload"):
    return upload_pdf(client, make_docx() if raw is None else raw, key=key, mime=DOCX_MIME)


def test_docx_original_mapping_background_review_export_and_recovery(
    pdf_client, session, monkeypatch, tmp_path
):
    settings = configure(monkeypatch, tmp_path)
    approve(pdf_client)
    raw = make_docx()
    response = upload_docx(pdf_client, raw)
    assert response.status_code == 201, response.text
    doc = response.json()
    assert doc["source_mime"] == DOCX_MIME and not doc["transcription_supported"]
    assert doc["sha256"] == hashlib.sha256(raw).hexdigest()
    assert doc["extraction"]["extractor"] == "docx-text-reflow-v1"
    assert "DOCX_LAYOUT_REVIEW_REQUIRED" in doc["extraction"]["flags"]
    assert [a["status"] for a in doc["suggested_answers"]] == ["answered"] * 3
    assert upload_docx(pdf_client, raw).json()["id"] == doc["id"]
    assert upload_docx(pdf_client, make_docx(["Q1: A"])).status_code == 409
    download = pdf_client.get(f"/api/v1/documents/{doc['id']}/source")
    assert download.content == raw and download.headers["content-type"] == DOCX_MIME
    assert download.headers["content-disposition"].endswith('.docx"')
    assert download.headers["cache-control"] == "private, no-store"
    preview = pdf_client.get(f"/api/v1/documents/{doc['id']}/pages/1/preview")
    assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")
    pixels = pymupdf.Pixmap(preview.content)
    assert pixels.width * pixels.height <= settings.pdf_preview_max_pixels * 1.01
    assert prepare(pdf_client, plan(doc)).status_code == 422
    payload = confirmation(doc)
    missing = copy.deepcopy(payload)
    missing["page_reviews"] = []
    assert (
        pdf_client.post(f"/api/v1/documents/{doc['id']}/confirm", json=missing).status_code == 422
    )
    saved = pdf_client.post(f"/api/v1/documents/{doc['id']}/confirm", json=payload)
    assert saved.status_code == 201, saved.text
    identifier = saved.json()["id"]
    response = pdf_client.post(
        f"/api/v1/assignments/{ASSIGNMENT_ID}/runs",
        json={
            "execution_mode": "background",
            "rubric_version_id": str(RUBRIC_ID),
            "submission_ids": [identifier],
            "idempotency_key": "docx-run",
        },
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    assert process(session)
    grades = pdf_client.get(f"/api/v1/submissions/{identifier}/grades").json()
    assert grades["status"] == "REVIEW_REQUIRED"
    assert [q["points"] for q in grades["questions"]][:2] == ["2.00", "3.00"]
    assert all(q["review"] for q in grades["questions"])
    numeric = grades["questions"][1]
    assert numeric["source"]["kind"] == "docx"
    evidence = numeric["criteria"][0]["evidence"][0]
    assert evidence["sha256"] == doc["sha256"] and evidence["excerpt"] == "2.18"
    assert (
        pdf_client.post(
            f"/api/v1/submissions/{identifier}/approve",
            json={"expected_revision": grades["revision"]},
        ).status_code
        == 409
    )
    assert (
        pdf_client.post(
            f"/api/v1/runs/{run_id}/exports", json={"idempotency_key": "before-review"}
        ).status_code
        == 409
    )
    values = {"choice": "2", "result": "3", "concept": "3", "interpretation": "1"}
    for question in grades["questions"]:
        review = question["review"]
        result = pdf_client.post(
            f"/api/v1/reviews/{review['id']}/resolve",
            json={
                "expected_revision": review["revision"],
                "reason": "Synthetic reference marks and DOCX source checked",
                "criteria": [
                    {"id": c["id"], "points": values[c["id"]]} for c in question["criteria"]
                ],
            },
        )
        assert result.status_code == 200, result.text
    final = result.json()
    assert final["total"] == "9.00"
    approved = pdf_client.post(
        f"/api/v1/submissions/{identifier}/approve", json={"expected_revision": final["revision"]}
    )
    assert approved.status_code == 200, approved.text
    export = pdf_client.post(
        f"/api/v1/runs/{run_id}/exports", json={"idempotency_key": "after-review"}
    )
    assert export.status_code == 200 and ",9.00,10.00,APPROVED" in export.text
    assert pdf_client.get(f"/api/v1/submissions/{identifier}/source").content == raw
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0
    backup = create_backup(pdf_client)
    path, _ = backups.backup_path(settings, actor(), UUID(backup["id"]))
    target = target_engine(tmp_path)
    try:
        storage = tmp_path / "restored-docx"
        codec.restore_archive(target, storage, path, settings, actor())
        with target.connect() as connection:
            for table in (DocumentUpload.__table__, File.__table__):
                assert list(codec.table_records(session.connection(), table)) == list(
                    codec.table_records(connection, table)
                )
            file = (
                connection.execute(select(File.__table__).where(File.mime == DOCX_MIME))
                .mappings()
                .one()
            )
            assert (storage / file["storage_key"]).read_bytes() == raw
    finally:
        target.dispose()


def test_docx_unicode_tables_and_explicit_page_breaks():
    raw = make_docx(
        body=(
            '<w:p><w:r><w:t>Q1: α + ∑ 中文</w:t><w:br w:type="page"/>'
            "<w:t>Q2: 2.18</w:t></w:r></w:p><w:tbl><w:tr><w:tc>"
            "<w:p><w:r><w:t>value</w:t></w:r></w:p></w:tc><w:tc>"
            "<w:p><w:r><w:t>12</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        )
    )
    doc = pdf_parser.run_document_worker(raw, workflow.get_settings())
    assert len(doc["pages"]) == 2
    assert "α + ∑ 中文" in doc["pages"][0]["text"]
    assert "Q2: 2.18" in doc["pages"][1]["text"]
    assert "value | 12" in doc["pages"][1]["text"]


@pytest.mark.parametrize(
    "case",
    [
        "not_docx",
        "truncated",
        "doctype",
        "traversal",
        "macro",
        "image",
        "math",
        "revision",
        "hidden",
        "strike",
        "superscript",
        "numbering",
        "header",
        "external",
        "glyph",
        "no_text",
        "expansion",
        "page_limit",
        "characters",
        "nested_table",
        "alternate",
        "duplicate",
        "symlink",
    ],
)
def test_invalid_or_lossy_docx_rejected_without_records(pdf_client, session, monkeypatch, case):
    approve(pdf_client)
    raw, body, extra = None, None, {}
    if case == "not_docx":
        raw = b"PK\x03\x04not-a-document"
    elif case == "truncated":
        raw = make_docx()[:-30]
    elif case == "doctype":
        extra["word/document.xml"] = (
            '<!DOCTYPE document [<!ENTITY x "hidden">]><document>&x;</document>'
        )
    elif case == "traversal":
        extra["../escape"] = "data"
    elif case == "macro":
        extra["word/vbaProject.bin"] = "data"
    elif case == "image":
        extra["word/media/image.png"] = "data"
    elif case in {"math", "revision", "hidden", "strike", "superscript", "numbering"}:
        content = {
            "math": '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"/>',
            "revision": "<w:ins/>",
            "hidden": "<w:vanish/>",
            "strike": "<w:strike/>",
            "superscript": '<w:vertAlign w:val="superscript"/>',
            "numbering": "<w:numPr/>",
        }[case]
        body = f"<w:p>{content}<w:r><w:t>Q1: B</w:t></w:r></w:p>"
    elif case == "header":
        extra["word/header1.xml"] = (
            f'<w:hdr xmlns:w="{W}"><w:p><w:r><w:t>Additional answer</w:t></w:r></w:p></w:hdr>'
        )
    elif case == "external":
        extra["word/_rels/document.xml.rels"] = (
            "<Relationships "
            'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="image" TargetMode="External" '
            'Target="https://example.invalid/never-fetch"/></Relationships>'
        )
    elif case == "nested_table":
        body = "<w:tbl><w:tr><w:tc><w:tbl/></w:tc></w:tr></w:tbl>"
    elif case == "alternate":
        body = "<w:p><AlternateContent/><w:r><w:t>Q1: B</w:t></w:r></w:p>"
    elif case in {"duplicate", "symlink"}:
        stream = io.BytesIO(make_docx())
        with zipfile.ZipFile(stream, "a") as archive:
            if case == "duplicate":
                with pytest.warns(UserWarning):
                    archive.writestr("word/document.xml", "duplicate")
            else:
                info = zipfile.ZipInfo("word/source-link")
                info.create_system = 3
                info.external_attr = 0o120777 << 16
                archive.writestr(info, "../outside")
        raw = stream.getvalue()
    elif case == "glyph":
        raw = make_docx(["Q1: 𝑥"])
    elif case == "no_text":
        raw = make_docx([""])
    else:
        changes = (
            {"docx_max_uncompressed_bytes": 100}
            if case == "expansion"
            else {"max_upload_pages": 1}
            if case == "page_limit"
            else {"pdf_max_text_chars": 3}
        )
        settings = workflow.get_settings().model_copy(update=changes)
        monkeypatch.setattr(workflow, "get_settings", lambda: settings)
        if case == "page_limit":
            body = '<w:p><w:r><w:t>Q1: B</w:t><w:br w:type="page"/><w:t>Q2: 2.18</w:t></w:r></w:p>'
    response = upload_docx(
        pdf_client, raw if raw is not None else make_docx(body=body, extra=extra)
    )
    assert response.status_code == 422, response.text
    assert session.scalar(select(func.count()).select_from(File)) == 0
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 0


def test_docx_tenant_and_original_hash_gates(pdf_client, session):
    approve(pdf_client)
    doc = upload_docx(pdf_client).json()
    app.dependency_overrides[get_actor] = lambda: Actor(
        uuid4(), workflow.get_settings().dev_user_id
    )
    for suffix in ["", "/source", "/pages/1/preview"]:
        assert pdf_client.get(f"/api/v1/documents/{doc['id']}{suffix}").status_code == 404
    app.dependency_overrides.pop(get_actor)
    row = session.get(DocumentUpload, UUID(doc["id"]))
    file = session.get(File, row.file_id)
    (workflow.get_settings().storage_root / file.storage_key).write_bytes(b"changed")
    assert pdf_client.get(f"/api/v1/documents/{doc['id']}/pages/1/preview").status_code == 409
    assert (
        pdf_client.post(
            f"/api/v1/documents/{doc['id']}/confirm", json=confirmation(doc)
        ).status_code
        == 409
    )


def test_docx_reflow_wraps_without_losing_source_words_and_preserves_link_text():
    words = [f"token{i}" for i in range(600)]
    raw = make_docx(["Q1: " + " ".join(words)])
    result = pdf_parser.run_document_worker(raw, workflow.get_settings())
    text = " ".join(page["text"] for page in result["pages"])
    assert len(result["pages"]) >= 2
    assert text.split() == ["Q1:", *words]
    for page in result["pages"]:
        assert all(0 <= v <= 1 for line in page["lines"] for v in line["bbox"])
    raw = make_docx(
        body="<w:p><w:hyperlink><w:r><w:t>Visible link text</w:t></w:r></w:hyperlink></w:p>"
    )
    result = pdf_parser.run_document_worker(raw, workflow.get_settings())
    assert result["pages"][0]["text"].strip() == "Visible link text"


def test_docx_region_transcription_rejected(pdf_client):
    from backend.tests.test_transcriptions import manual

    approve(pdf_client)
    doc = upload_docx(pdf_client).json()
    assert manual(pdf_client, doc).status_code == 422


def test_docx_postgres_workflow(tmp_path, monkeypatch, rubric_data):
    import os

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from backend.app.domain.documents import DocumentConfirmation
    from backend.app.domain.requests import AssignmentCreate, RunCreate
    from backend.app.domain.rubric import Rubric
    from backend.app.seed import COURSE_ID, seed
    from backend.app.services import documents

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL not configured")
    config = Config("alembic.ini")
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    engine = create_engine(url)
    settings = workflow.get_settings().model_copy(
        update={
            "storage_root": tmp_path / "storage",
            "llm_provider": "fake",
            "live_api_enabled": False,
            "vision_transcription_enabled": False,
        }
    )
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    identity = actor()
    try:
        with Session(engine) as db:
            seed(db)
            assignment = workflow.create_assignment(
                db,
                identity,
                AssignmentCreate(
                    course_id=COURSE_ID, title="Synthetic DOCX integration", max_points="10"
                ),
            )
            identifier = UUID(assignment["id"])
            rubric = workflow.create_rubric(
                db, identity, identifier, Rubric.model_validate(rubric_data)
            )
            workflow.approve_rubric(db, identity, UUID(rubric["id"]), rubric["revision"])
            raw = make_docx()
            doc = documents.upload(db, identity, identifier, raw, str(uuid4()))
            payload = confirmation(doc)
            payload["idempotency_key"] = str(uuid4())
            submission = documents.confirm(
                db, identity, UUID(doc["id"]), DocumentConfirmation.model_validate(payload)
            )
            run = workflow.create_run(
                db,
                identity,
                identifier,
                RunCreate(
                    rubric_version_id=rubric["id"],
                    submission_ids=[submission["id"]],
                    idempotency_key=str(uuid4()),
                ),
            )
            assert run["status"] == "COMPLETED"
            grades = workflow.grades_view(db, identity, UUID(submission["id"]))
            assert grades["status"] == "REVIEW_REQUIRED"
            assert all(q["source"]["kind"] == "docx" and q["review"] for q in grades["questions"])
            assert [q["points"] for q in grades["questions"]][:2] == ["2.00", "3.00"]
    finally:
        engine.dispose()


def test_unused_office_styles_and_math_settings_are_not_answer_content():
    styles = (
        f'<w:styles xmlns:w="{W}"><w:style w:styleId="Superscript">'
        '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>'
        '<w:style w:styleId="Plain" w:default="1"/></w:styles>'
    )
    settings = '<m:mathPr xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"/>'
    raw = make_docx(extra={"word/styles.xml": styles, "word/settings.xml": settings})
    result = pdf_parser.run_document_worker(raw, workflow.get_settings())
    assert result["pages"][0]["text"].startswith("Q1: B")
    raw = make_docx(
        body='<w:p><w:pPr><w:pStyle w:val="Superscript"/></w:pPr><w:r><w:t>Q1: B</w:t></w:r></w:p>',
        extra={"word/styles.xml": styles},
    )
    with pytest.raises(workflow.WorkflowError, match="applied DOCX style"):
        pdf_parser.run_document_worker(raw, workflow.get_settings())
