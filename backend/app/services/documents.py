"""Local document extraction and explicit, immutable question mapping."""

import hashlib
import re
from datetime import UTC, datetime

from sqlalchemy import select

from backend.app.api.dependencies import require_course
from backend.app.domain.documents import DocumentConfirmation
from backend.app.domain.requests import SubmissionCreate, TypedAnswer
from backend.app.domain.source_formats import DOCX_MIME, source_mime
from backend.app.models import ConfirmedTranscription, DocumentUpload, File, Question, RubricVersion
from backend.app.services import workflow as flow
from backend.app.services.pdf_parser import run_document_worker
from backend.app.storage.local import LocalStorage


def authorize_upload(session, actor, assignment_id):
    assignment = flow.assignment_access(session, actor, assignment_id)
    require_course(session, actor, assignment.course_id, write=True)
    if assignment.status == "ARCHIVED":
        raise flow.WorkflowError(409, "Assignment is archived")
    return assignment


def access(session, actor, identifier, *, write=False):
    row = flow.scoped(session, actor, DocumentUpload, identifier, lock=write)
    flow.assignment_access(session, actor, row.assignment_id, write=write)
    from backend.app.services.paper_archives import contains

    if contains(session, actor.tenant_id, document_id=row.id):
        raise flow.WorkflowError(404, "Document not found")
    return row


def suggested_answers(extraction: dict, question_ids: list[str]) -> tuple[list, list]:
    aliases = {q: q for q in question_ids}
    for q in question_ids:
        if re.fullmatch(r"Q\d+(?:\.[a-zA-Z0-9]+)*", q, re.IGNORECASE):
            aliases.setdefault(q[1:], q)
    if len({a.casefold() for a in aliases}) != len(aliases):
        return [{"question_id": q, "status": "missing", "ranges": []} for q in question_ids], [
            "AMBIGUOUS_QUESTION_LABELS"
        ]
    pattern = re.compile(
        r"^\s*(?:Question\s+)?("
        + "|".join(re.escape(q) for q in sorted(aliases, key=len, reverse=True))
        + r")(?=$|[\s:.)-])(?:\s*[:.)-]?\s*)",
        re.IGNORECASE,
    )
    canonical = {alias.casefold(): q for alias, q in aliases.items()}
    found = {q: [] for q in question_ids}
    headings, current, sequence = [], None, []
    flags = []
    unread_scans = any(
        "IMAGE_CONTENT_PRESENT" in page.get("flags", []) and not page["text"].strip()
        for page in extraction["pages"]
    )
    if unread_scans:
        flags.append("HANDWRITING_RECOGNITION_REQUIRED")
    for page in extraction["pages"]:
        for line in page["lines"]:
            match = pattern.match(line["text"])
            if match and not re.search(
                r"Question\s", line["text"][: match.start(1)], re.IGNORECASE
            ):
                label = match.group(1)
                suffix = line["text"][match.start(1) + len(label) :]
                if label[0].isdigit() and not re.match(r"^\s*(?:[:)]|\.(?=\s|$))", suffix):
                    match = None  # A bare number or decimal is answer text, not a question heading.
            start = line["start"]
            if match:
                current = canonical[match.group(1).casefold()]
                headings.append(current)
                sequence.append(current)
                start += match.end()
            elif re.match(
                r"^\s*(?:(?:Question\s+|Q)\d+[a-zA-Z0-9.]*\s*[:.)-]?|"
                r"\d+(?:[.:)](?=\s)|:|\)))",
                line["text"],
                re.IGNORECASE,
            ):
                flags.append("UNKNOWN_QUESTION_HEADING")
                current = None
            if current and start < line["end"]:
                found[current].append({"page": page["number"], "start": start, "end": line["end"]})
    if len(set(headings)) != len(headings):
        flags.append("REPEATED_QUESTION_HEADING")
    expected_order = [q for q in question_ids if q in headings]
    if sequence != expected_order:
        flags.append("QUESTION_ORDER_REQUIRES_CHECK")
    if (
        extraction.get("source_mime") == "text/plain"
        and len(question_ids) == 1
        and not headings
        and not flags
    ):
        ranges = [
            {"page": page["number"], "start": line["start"], "end": line["end"]}
            for page in extraction["pages"]
            for line in page["lines"]
            if line["text"].strip()
        ]
        return [
            {
                "question_id": question_ids[0],
                "status": "answered" if ranges else "missing",
                "ranges": ranges,
            }
        ], []
    output = [
        {
            "question_id": q,
            "status": "answered"
            if found[q]
            else "ambiguous"
            if q in headings or unread_scans
            else "missing",
            "ranges": found[q],
        }
        for q in question_ids
    ]
    return output, sorted(set(flags))


def view(session, actor, row):
    questions = list(
        session.scalars(
            select(Question)
            .where(
                Question.tenant_id == actor.tenant_id,
                Question.rubric_version_id == row.rubric_version_id,
            )
            .order_by(Question.created_at, Question.id)
        )
    )
    # Rubric order is authoritative; database insertion timestamps are not question numbering.
    rubric = flow.scoped(session, actor, RubricVersion, row.rubric_version_id)
    ids = [q["id"] for q in rubric.content["questions"]]
    suggestions, flags = suggested_answers(row.extraction, ids)
    file = flow.scoped(session, actor, File, row.file_id)
    from backend.app.services import automatic_recognition, reading_suggestions

    readings, failures = reading_suggestions.current(session, actor, row)
    return {
        "id": str(row.id),
        "revision": row.revision,
        "state": row.state,
        "rubric_version_id": str(row.rubric_version_id),
        "sha256": file.sha256,
        "source_mime": file.mime,
        "preparation": row.extraction.get("preparation"),
        "answer_revision_of": row.extraction.get("answer_revision_of"),
        "extraction": row.extraction,
        "mapping_flags": flags,
        "suggested_answers": suggestions,
        "reading_suggestions": readings,
        "recognition_job": automatic_recognition.for_document(session, actor, row.id),
        "reading_failures": failures,
        "checked_readings": reading_suggestions.checked(session, actor, row),
        "identical_read_upload": reading_suggestions.identical_upload(
            session, actor, row, file, readings
        )
        if row.state == "MAPPING_REQUIRED"
        else None,
        "questions": [
            {
                "id": q,
                "max_points": str(next(x.max_points for x in questions if x.external_id == q)),
            }
            for q in ids
        ],
        "submission_id": str(row.submission_id) if row.submission_id else None,
        "transcription_supported": file.mime != DOCX_MIME,
        "vision_enabled": flow.get_settings().live_api_enabled
        and flow.get_settings().vision_transcription_enabled,
        "vision_model": flow.get_settings().openai_vision_model,
        "transcription_request_limit_usd": str(
            min(
                flow.get_settings().run_budget_usd,
                flow.assignment_access(session, actor, row.assignment_id).budget_limit_usd,
            )
        ),
    }


def upload(session, actor, assignment_id, content: bytes, key: str, *, text_source=False):
    assignment = authorize_upload(session, actor, assignment_id)
    settings = flow.get_settings()
    if not key or len(key) > 120:
        raise flow.WorkflowError(422, "Upload requires an idempotency key of 1–120 characters")
    if key.startswith(("intake:", "prepare:", "answers:")):
        raise flow.WorkflowError(422, "This upload key prefix is reserved")
    if len(content) > settings.max_upload_bytes:
        raise flow.WorkflowError(413, "Document exceeds the upload size limit")
    mime = "text/plain" if text_source else source_mime(content)
    if mime is None:
        raise flow.WorkflowError(415, "Upload a valid PDF, JPG, PNG or DOCX file")
    request_hash = hashlib.sha256(content).hexdigest()
    existing = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == assignment.id,
            DocumentUpload.idempotency_key == key,
        )
    )
    if existing:
        if existing.request_hash != request_hash:
            raise flow.WorkflowError(409, "Idempotency key was used for a different document")
        return view(session, actor, existing)
    rubric = session.scalar(
        select(RubricVersion)
        .where(
            RubricVersion.tenant_id == actor.tenant_id,
            RubricVersion.assignment_id == assignment.id,
            RubricVersion.state == "APPROVED",
        )
        .order_by(RubricVersion.version_no.desc())
    )
    if rubric is None:
        raise flow.WorkflowError(409, "Approve a rubric before uploading a submission document")
    extraction = run_document_worker(content, settings, text_source=text_source)
    if text_source:
        ids = [q["id"] for q in rubric.content["questions"]]
        answers, flags = suggested_answers(extraction, ids)
        if not any(a["ranges"] for a in answers) or "UNKNOWN_QUESTION_HEADING" in flags:
            raise flow.WorkflowError(
                422,
                "Add the rubric's question numbers (for example Q1, Q2) above each pasted answer.",
            )
    saved = LocalStorage(settings.storage_root, settings.max_upload_bytes).put(
        actor.tenant_id,
        assignment.course_id,
        content,
    )
    file = File(
        tenant_id=actor.tenant_id,
        course_id=assignment.course_id,
        storage_key=saved.key,
        mime=mime,
        sha256=saved.sha256,
        size_bytes=saved.size_bytes,
    )
    session.add(file)
    session.flush()
    row = record_extraction(session, actor, assignment, rubric, file, extraction, key, request_hash)
    session.commit()
    return view(session, actor, row)


def record_extraction(session, actor, assignment, rubric, file, extraction, key, request_hash):
    """Persist an extraction atomically inside the caller's transaction."""
    existing = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == assignment.id,
            DocumentUpload.idempotency_key == key,
        )
    )
    if existing:
        if (
            existing.request_hash != request_hash
            or existing.rubric_version_id != rubric.id
            or existing.file_id != file.id
        ):
            raise flow.WorkflowError(409, "Document idempotency conflict")
        return existing
    row = DocumentUpload(
        tenant_id=actor.tenant_id,
        assignment_id=assignment.id,
        rubric_version_id=rubric.id,
        file_id=file.id,
        idempotency_key=key,
        request_hash=request_hash,
        extraction=extraction,
    )
    session.add(row)
    session.flush()
    flow.audit(
        session, actor, "document.extracted", row.id, "Local document extraction; mapping required"
    )
    return row


def source_reference(page, source_range):
    if source_range.end > len(page["text"]):
        raise flow.WorkflowError(422, "Source offsets are outside the extracted page")
    lines = [
        line
        for line in page["lines"]
        if line["start"] < source_range.end and line["end"] > source_range.start
    ]
    bbox = (
        [
            min(line["bbox"][0] for line in lines),
            min(line["bbox"][1] for line in lines),
            max(line["bbox"][2] for line in lines),
            max(line["bbox"][3] for line in lines),
        ]
        if lines
        else None
    )
    return {
        "page": source_range.page,
        "text_start": source_range.start,
        "text_end": source_range.end,
        "bbox": bbox,
        "excerpt": page["text"][source_range.start : source_range.end],
    }


def confirm(session, actor, identifier, data: DocumentConfirmation):
    row = access(session, actor, identifier, write=True)
    confirmation_payload = data.model_dump(mode="json")
    for answer in confirmation_payload["answers"]:
        if not answer.get("transcription_ids"):
            answer.pop("transcription_ids", None)
    confirmation_hash = flow.digest(confirmation_payload)
    if row.state == "CONFIRMED":
        if row.confirmation_hash != confirmation_hash:
            raise flow.WorkflowError(
                409, "Confirmed mapping is immutable; upload as a new revision"
            )
        return flow.submission_view(flow.submission_access(session, actor, row.submission_id))
    flow.check_revision(row.revision, data.expected_revision)
    content_mime = source_mime(original_bytes(session, actor, row))
    rubric = flow.scoped(session, actor, RubricVersion, row.rubric_version_id)
    expected = {q["id"] for q in rubric.content["questions"]}
    if len(data.answers) != len(expected) or {a.question_id for a in data.answers} != expected:
        raise flow.WorkflowError(
            422, "Confirm each exact question ID once, including missing answers"
        )
    pages = {page["number"]: page for page in row.extraction["pages"]}
    checks = {p.page: p.status for p in data.page_reviews}
    if len(checks) != len(data.page_reviews) or set(checks) != set(pages):
        raise flow.WorkflowError(422, "Review every original page once before confirming")
    answers, references = [], {}
    all_ranges = []
    all_regions = []
    for mapped in data.answers:
        refs = []
        for source_range in mapped.ranges:
            if source_range.page not in pages:
                raise flow.WorkflowError(422, "Source page does not exist in this document")
            refs.append(source_reference(pages[source_range.page], source_range))
            all_ranges.append((mapped.question_id, source_range))
        transcribed = []
        if len(set(mapped.transcription_ids)) != len(mapped.transcription_ids):
            raise flow.WorkflowError(422, "Duplicate transcription regions")
        for identifier in mapped.transcription_ids:
            item = flow.scoped(session, actor, ConfirmedTranscription, identifier)
            if item.document_id != row.id or item.question_id != mapped.question_id:
                raise flow.WorkflowError(
                    422, "Transcription belongs to another document or question"
                )
            if mapped.status == "missing" or (
                item.status in {"ambiguous", "illegible", "crossed_out"}
                and mapped.status not in {"ambiguous", "illegible", "crossed_out"}
            ):
                raise flow.WorkflowError(
                    422, "Uncertain transcription must remain unresolved in the mapping"
                )
            refs.append({"page": item.page, "bbox": item.bbox, "excerpt": item.text})
            transcribed.append(
                {
                    "id": str(item.id),
                    "status": item.status,
                    "reason": item.reason,
                    "ai_request_id": str(item.ai_request_id) if item.ai_request_id else None,
                }
            )
            all_regions.append((mapped.question_id, item.page, item.bbox))
        text = "\n".join(ref["excerpt"] for ref in refs)
        answers.append(TypedAnswer(question_id=mapped.question_id, status=mapped.status, text=text))
        references[mapped.question_id] = {
            "kind": "text"
            if row.extraction.get("source_mime") == "text/plain"
            else "docx"
            if content_mime == DOCX_MIME
            else "pdf"
            if content_mime == "application/pdf"
            else "image",
            "document_id": str(row.id),
            "file_sha256": row.request_hash,
            "page_count": len(row.extraction["pages"]),
            "references": refs,
            "flags": ["TRANSCRIPTION_GRADE_REVIEW_REQUIRED"] if transcribed else [],
            "transcriptions": transcribed,
        }
    for source in references.values():
        if content_mime == DOCX_MIME:
            source["flags"].append("DOCX_LAYOUT_REVIEW_REQUIRED")
        if row.extraction.get("preparation"):
            from backend.app.services.scan_preparation import original_references

            source["preparation"] = row.extraction["preparation"]
            source["original_references"] = original_references(row, source["references"])
        if not source["transcriptions"]:
            source.pop("transcriptions")
    # A saved OCR draft is not a submitted answer. Never silently discard it and submit
    # an empty unresolved placeholder when the user intended to send the reading for grading.
    from backend.app.services import reading_suggestions

    drafts, _ = reading_suggestions.current(session, actor, row)
    for draft in drafts:
        mapped = next(a for a in data.answers if a.question_id == draft["question_id"])
        if mapped.status == "missing":
            continue  # An explicit human missing-answer decision still remains unscored.
        regions = [session.get(ConfirmedTranscription, i) for i in mapped.transcription_ids]
        if not any(
            item
            and item.page == draft["page"]
            and reading_suggestions.contains(item.bbox, draft["bbox"])
            for item in regions
        ):
            raise flow.WorkflowError(
                422,
                f"Check and save {draft['question_id']} on page {draft['page']} "
                "before adding this paper",
            )
    for question_id, page, box in all_regions:
        for other, source in references.items():
            if other == question_id:
                continue
            if any(
                ref["page"] == page
                and ref.get("bbox")
                and max(box[0], ref["bbox"][0]) < min(box[2], ref["bbox"][2])
                and max(box[1], ref["bbox"][1]) < min(box[3], ref["bbox"][3])
                for ref in source["references"]
            ):
                source["flags"].append("SOURCE_OVERLAP")
                references[question_id]["flags"].append("SOURCE_OVERLAP")
    for question_id, a in all_ranges:
        if any(
            question_id != other and a.page == b.page and a.start < b.end and b.start < a.end
            for other, b in all_ranges
        ):
            references[question_id]["flags"].append("SOURCE_OVERLAP")
    if "needs_review" in checks.values():
        for source in references.values():
            source["flags"].append("SOURCE_PAGE_REVIEW_REQUIRED")
    row.confirmation_hash = confirmation_hash
    row.confirmation = confirmation_payload
    row.confirmed_by, row.confirmed_at = actor.user_id, datetime.now(UTC)
    result = flow.add_submission(
        session,
        actor,
        row.assignment_id,
        SubmissionCreate(
            pseudonym=data.pseudonym,
            idempotency_key=data.idempotency_key,
            answers=answers,
        ),
        source_document=row,
        source_references=references,
    )
    return result


def original_bytes(session, actor, row):
    assignment = flow.assignment_access(session, actor, row.assignment_id)
    file = flow.scoped(session, actor, File, row.file_id)
    content = LocalStorage(
        flow.get_settings().storage_root, flow.get_settings().max_upload_bytes
    ).read(
        actor.tenant_id,
        assignment.course_id,
        file.storage_key,
    )
    if hashlib.sha256(content).hexdigest() != file.sha256 or file.sha256 != row.request_hash:
        raise flow.WorkflowError(409, "Stored source integrity check failed")
    if row.extraction.get("preparation"):
        from backend.app.services.scan_preparation import verify_originals

        verify_originals(session, actor, row)
    return content


def preview(session, actor, identifier, page):
    row = access(session, actor, identifier)
    if page not in {p["number"] for p in row.extraction["pages"]}:
        raise flow.WorkflowError(404, "Page not found")
    return run_document_worker(
        original_bytes(session, actor, row),
        flow.get_settings(),
        page=page,
        text_source=row.extraction.get("source_mime") == "text/plain",
    )
