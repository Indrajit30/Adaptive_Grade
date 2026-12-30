"""Read-only bridge from saved AI proposals to the document-mapping draft."""

from sqlalchemy import func, select

from backend.app.models import ConfirmedTranscription, DocumentUpload, File, TranscriptionRequest


def contains(outer, inner):
    return (
        outer[0] <= inner[0]
        and outer[1] <= inner[1]
        and outer[2] >= inner[2]
        and outer[3] >= inner[3]
    )


def current(session, actor, document):
    from backend.app.services import transcriptions

    rows = list(
        session.scalars(
            select(TranscriptionRequest)
            .where(
                TranscriptionRequest.tenant_id == actor.tenant_id,
                TranscriptionRequest.document_id == document.id,
            )
            .order_by(
                TranscriptionRequest.created_at.desc(),
                TranscriptionRequest.finished_at.desc(),
                TranscriptionRequest.id.desc(),
            )
            .limit(200)
        )
    )
    readings, failures = [], []
    for row in rows:
        if row.crop_metadata.get("operation") == "page_layout":
            continue
        view = transcriptions.request_view(session, actor, row)
        newer = [
            r
            for r in readings
            if r["question_id"] == view["question_id"]
            and r["page"] == view["page"]
            and contains(r["bbox"], view["bbox"])
        ]
        if newer:
            continue  # An older partial crop should not duplicate the newer encompassing reading.
        if view["proposal"] is not None:
            readings.append(view)
        elif view["status"] == "FAILED":
            failures.append(
                {key: view[key] for key in ("id", "question_id", "page", "bbox", "error_code")}
            )
    failures = [
        f
        for f in failures
        if not any(
            r["question_id"] == f["question_id"]
            and r["page"] == f["page"]
            and contains(r["bbox"], f["bbox"])
            for r in readings
        )
    ]
    return sorted(readings, key=lambda r: (r["question_id"], r["page"], r["id"])), failures


def identical_upload(session, actor, document, file, readings=None):
    """Offer navigation, never transfer or auto-confirm another upload's records."""
    candidates = session.execute(
        select(
            DocumentUpload.id,
            func.count(TranscriptionRequest.id).label("reading_count"),
        )
        .join(File, File.id == DocumentUpload.file_id)
        .join(TranscriptionRequest, TranscriptionRequest.document_id == DocumentUpload.id)
        .where(
            DocumentUpload.tenant_id == actor.tenant_id,
            File.tenant_id == actor.tenant_id,
            TranscriptionRequest.tenant_id == actor.tenant_id,
            DocumentUpload.id != document.id,
            DocumentUpload.assignment_id == document.assignment_id,
            DocumentUpload.rubric_version_id == document.rubric_version_id,
            DocumentUpload.state == "MAPPING_REQUIRED",
            File.sha256 == file.sha256,
            File.mime == file.mime,
            TranscriptionRequest.status == "COMPLETED",
            func.coalesce(
                TranscriptionRequest.crop_metadata["operation"].as_string(), "transcription"
            )
            != "page_layout",
        )
        .group_by(DocumentUpload.id)
        .order_by(func.count(TranscriptionRequest.id).desc(), DocumentUpload.id)
        .limit(10)
    ).all()
    present = {(r["question_id"], r["page"]) for r in readings or []}
    best, best_extra = None, set()
    for row in candidates:
        available = set(
            session.execute(
                select(TranscriptionRequest.question_id, TranscriptionRequest.page).where(
                    TranscriptionRequest.tenant_id == actor.tenant_id,
                    TranscriptionRequest.document_id == row.id,
                    TranscriptionRequest.status == "COMPLETED",
                    func.coalesce(
                        TranscriptionRequest.crop_metadata["operation"].as_string(), "transcription"
                    )
                    != "page_layout",
                )
            ).all()
        )
        extra = available - present
        if len(extra) > len(best_extra):
            best, best_extra = row, extra
    if best is None:
        return None
    result = {"document_id": str(best.id), "reading_count": best.reading_count}
    if present:
        result["additional_answers"] = [
            {"question_id": q, "page": p} for q, p in sorted(best_extra)
        ]
    return result


def checked(session, actor, document):
    from backend.app.services.transcriptions import confirmed_view

    rows = session.scalars(
        select(ConfirmedTranscription)
        .where(
            ConfirmedTranscription.tenant_id == actor.tenant_id,
            ConfirmedTranscription.document_id == document.id,
        )
        .order_by(ConfirmedTranscription.created_at.desc(), ConfirmedTranscription.id.desc())
        .limit(200)
    )
    result = []
    for row in rows:
        value = confirmed_view(row)
        if not any(
            r["question_id"] == value["question_id"]
            and r["page"] == value["page"]
            and contains(r["bbox"], value["bbox"])
            for r in result
        ):
            result.append(value)
    return sorted(result, key=lambda r: (r["question_id"], r["page"], r["id"]))
