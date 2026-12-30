"""Immutable prepared PDFs and explicit links back to unchanged original pages."""

import copy
import hashlib
from uuid import UUID

from sqlalchemy import select

from backend.app.domain.documents import original_bbox
from backend.app.domain.source_formats import DOCX_MIME
from backend.app.models import DocumentUpload, File, RubricVersion
from backend.app.services import documents
from backend.app.services import workflow as flow
from backend.app.services.pdf_parser import prepare_documents, run_pdf_worker
from backend.app.storage.local import LocalStorage


def origins(row):
    prepared = row.extraction.get("preparation")
    if prepared:
        return prepared["pages"]
    return None


def verify_originals(session, actor, row):
    """Prepared bytes cannot hide missing/changed originals or cross-assignment provenance."""
    for origin in {p["document_id"]: p for p in (origins(row) or [])}.values():
        root = documents.access(session, actor, UUID(origin["document_id"]))
        if (
            root.assignment_id != row.assignment_id
            or root.rubric_version_id != row.rubric_version_id
            or origins(root) is not None
            or str(root.file_id) != origin["file_id"]
            or root.request_hash != origin["sha256"]
        ):
            raise flow.WorkflowError(409, "Prepared source provenance is inconsistent")
        documents.original_bytes(session, actor, root)


def original_references(row, references):
    pages = origins(row)
    if pages is None:
        return []
    return [
        {
            **pages[ref["page"] - 1],
            "bbox": original_bbox(ref.get("bbox"), pages[ref["page"] - 1]["rotation"]),
            "excerpt": ref.get("excerpt", ""),
        }
        for ref in references
    ]


def prepare(session, actor, assignment_id, data):
    assignment = documents.authorize_upload(session, actor, assignment_id)
    # Serialize layout creation with rubric/assignment writes, without mutating source documents.
    flow.assignment_access(session, actor, assignment.id, write=True)
    key = "prepare:" + data.idempotency_key
    request_hash = flow.digest(data.model_dump(mode="json"))
    existing = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == assignment.id,
            DocumentUpload.idempotency_key == key,
        )
    )
    if existing:
        if (existing.extraction.get("preparation") or {}).get("request_hash") != request_hash:
            raise flow.WorkflowError(409, "Preparation key was used for a different page layout")
        return documents.view(session, actor, existing)
    ids = list(dict.fromkeys(p.document_id for p in data.pages))
    sources = [documents.access(session, actor, identifier) for identifier in ids]
    rubric_id = sources[0].rubric_version_id
    if any(s.assignment_id != assignment.id or s.rubric_version_id != rubric_id for s in sources):
        raise flow.WorkflowError(
            422, "Combine only papers from this assignment and the same rubric"
        )
    if any(s.state != "MAPPING_REQUIRED" for s in sources):
        raise flow.WorkflowError(409, "Confirmed papers cannot be prepared; upload a new source")
    expected = {(s.id, p["number"]) for s in sources for p in s.extraction["pages"]}
    selected = [(p.document_id, p.page) for p in data.pages]
    if len(selected) != len(expected) or set(selected) != expected:
        raise flow.WorkflowError(422, "Include every selected source page exactly once")
    settings = flow.get_settings()
    if len(data.pages) > settings.max_upload_pages:
        raise flow.WorkflowError(422, "Prepared page count exceeds the configured limit")
    files = [flow.scoped(session, actor, File, s.file_id) for s in sources]
    if any(file.mime == DOCX_MIME for file in files):
        raise flow.WorkflowError(
            422, "DOCX uses a reflowed text preview; export PDF for scan preparation"
        )
    if sum(f.size_bytes + 4 for f in files) > settings.preparation_max_bytes:
        raise flow.WorkflowError(413, "Selected originals exceed the scan preparation size limit")
    indices = {identifier: i for i, identifier in enumerate(ids)}
    provenance, worker_pages = [], []
    for page in data.pages:
        index = indices[page.document_id]
        row, file = sources[index], files[index]
        if origins(row):
            origin = copy.deepcopy(origins(row)[page.page - 1])
            origin["rotation"] = (origin["rotation"] + page.rotation) % 360
        else:
            origin = {
                "document_id": str(row.id),
                "file_id": str(file.id),
                "sha256": file.sha256,
                "mime": file.mime,
                "page": page.page,
                "rotation": page.rotation,
            }
        provenance.append(origin)
        worker_pages.append({"source": index, "page": page.page, "rotation": page.rotation})
    if len({(p["document_id"], p["page"]) for p in provenance}) != len(provenance):
        raise flow.WorkflowError(422, "The layout includes the same original page more than once")
    contents = [documents.original_bytes(session, actor, s) for s in sources]
    output = prepare_documents(contents, worker_pages, settings)
    extraction = run_pdf_worker(output, settings)
    extraction["preparation"] = {
        "version": "1",
        "request_hash": request_hash,
        "pages": provenance,
        "inputs": [{"document_id": str(s.id), "sha256": s.request_hash} for s in sources],
    }
    extraction["flags"] = sorted(set(extraction["flags"] + ["PREPARED_COPY_CHECK_REQUIRED"]))
    saved = LocalStorage(settings.storage_root, settings.max_upload_bytes).put(
        actor.tenant_id,
        assignment.course_id,
        output,
    )
    file = File(
        tenant_id=actor.tenant_id,
        course_id=assignment.course_id,
        storage_key=saved.key,
        mime="application/pdf",
        sha256=saved.sha256,
        size_bytes=saved.size_bytes,
    )
    session.add(file)
    session.flush()
    rubric = flow.scoped(session, actor, RubricVersion, rubric_id)
    row = documents.record_extraction(
        session,
        actor,
        assignment,
        rubric,
        file,
        extraction,
        key,
        hashlib.sha256(output).hexdigest(),
    )
    flow.audit(
        session,
        actor,
        "document.prepared",
        row.id,
        "New prepared copy; originals retained; fresh mapping and page review required",
    )
    session.commit()
    return documents.view(session, actor, row)
