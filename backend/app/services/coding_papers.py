"""Source-bound code intake and explicit question mapping, separate from OCR."""

import hashlib
from uuid import UUID

from sqlalchemy import select

from backend.app.domain.documents import AutomaticExamCreate
from backend.app.domain.requests import SubmissionCreate, TypedAnswer
from backend.app.models import AutomaticExam, DocumentUpload, File
from backend.app.services import automatic_exams, documents
from backend.app.services import workflow as flow
from backend.app.storage.local import LocalStorage


def source_bytes(pages):
    return "\n\n".join(f"# --- {p['question_id']} ---\n{p['text']}" for p in pages).encode("utf-8")


def validate_tests(rubric, tests):
    questions = {q["id"]: {c["id"] for c in q["criteria"]} for q in rubric.content["questions"]}
    keys = [(t.question_id, t.criterion_id) for t in tests]
    if len(keys) != len(set(keys)) or sum(len(t.cases) for t in tests) > 20:
        raise flow.WorkflowError(422, "Use unique criterion test groups and at most 20 tests")
    if any(q not in questions or c not in questions[q] for q, c in keys):
        raise flow.WorkflowError(422, "Map tests to exact questions and criteria in this rubric")


def create(session, actor, assignment_id, data):
    assignment = flow.assignment_access(session, actor, assignment_id, write=True, instructor=True)
    rubric = flow.rubric_access(session, actor, data.rubric_version_id)
    if rubric.assignment_id != assignment.id or rubric.state != "APPROVED":
        raise flow.WorkflowError(409, "Choose this assessment’s saved marking scheme")
    if any(
        q["type"] not in {"text", "math"} or any(c.get("math_check") for c in q["criteria"])
        for q in rubric.content["questions"]
    ):
        raise flow.WorkflowError(
            422,
            "Coding needs descriptive criteria, not a numeric or multiple-choice answer key",
        )
    expected = {q["id"] for q in rubric.content["questions"]}
    if set(a.question_id for a in data.answers) != expected:
        raise flow.WorkflowError(
            422, "Supply one code answer for each rubric question; leave missing answers empty"
        )
    validate_tests(rubric, data.tests)
    settings = flow.get_settings()
    if (
        settings.recovery_read_only
        or not settings.live_api_enabled
        or settings.llm_provider != "openai"
    ):
        raise flow.WorkflowError(409, "Coding review is disabled on this server")
    if data.spend_cap_usd > min(settings.run_budget_usd, assignment.budget_limit_usd):
        raise flow.WorkflowError(422, "Paper limit exceeds the workspace spending limit")
    from backend.app.domain.rubric import Question
    from backend.app.services.grading_policy import half_mark_question

    try:
        for value in rubric.content["questions"]:
            half_mark_question(Question.model_validate(value))
    except ValueError as exc:
        raise flow.WorkflowError(422, str(exc)) from exc
    pages = []
    for number, answer in enumerate(data.answers, 1):
        offset, lines = 0, []
        for line in answer.code.splitlines(keepends=True):
            content = line.rstrip("\r\n")
            lines.append(
                {"text": content, "start": offset, "end": offset + len(content), "bbox": None}
            )
            offset += len(line)
        pages.append(
            {
                "number": number,
                "question_id": answer.question_id,
                "text": answer.code,
                "lines": lines,
                "flags": [],
            }
        )
    raw = source_bytes(pages)
    key = "code-" + data.idempotency_key
    fingerprint = flow.digest(data.model_dump(mode="json"))
    old = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == assignment.id,
            DocumentUpload.idempotency_key == key,
        )
    )
    if old:
        job = session.scalar(
            select(AutomaticExam).where(
                AutomaticExam.document_id == old.id, AutomaticExam.tenant_id == actor.tenant_id
            )
        )
        if job and (job.options.get("coding") or {}).get("request_hash") == fingerprint:
            return automatic_exams.view(session, job)
        if (
            job
            or old.request_hash != hashlib.sha256(raw).hexdigest()
            or old.rubric_version_id != rubric.id
        ):
            raise flow.WorkflowError(409, "This upload key was already used; start a new upload")
        doc = old
    else:
        saved = LocalStorage(settings.storage_root, settings.max_upload_bytes).put(
            actor.tenant_id, assignment.course_id, raw
        )
        file = File(
            tenant_id=actor.tenant_id,
            course_id=assignment.course_id,
            storage_key=saved.key,
            mime="text/plain",
            sha256=saved.sha256,
            size_bytes=saved.size_bytes,
        )
        session.add(file)
        session.flush()
        doc = documents.record_extraction(
            session,
            actor,
            assignment,
            rubric,
            file,
            {
                "schema_version": "1.0",
                "extractor": "python-source-v1",
                "source_mime": "text/plain",
                "pages": pages,
                "flags": [],
            },
            key,
            saved.sha256,
        )
        session.commit()
    return automatic_exams.create(
        session,
        actor,
        doc.id,
        AutomaticExamCreate(
            model_profile="coding-economy",
            grading_strategy="text_only",
            grading_style=data.grading_style,
            idempotency_key=key,
            pseudonym=data.pseudonym,
            spend_cap_usd=data.spend_cap_usd,
            allow_live=data.allow_live,
            content_authorized=data.content_authorized,
        ),
        coding_options={
            "language": "python",
            "request_hash": fingerprint,
            "tests": [t.model_dump(mode="json") for t in data.tests],
            "test_rule": (
                "All cases must pass for a tested criterion; other criteria use the rubric. "
                "Surrounding output whitespace is ignored."
            ),
            "authorized_by": str(actor.user_id),
        },
    )


def machine_submission(session, actor, job, doc):
    if doc.submission_id:
        return doc.submission_id
    raw = documents.original_bytes(session, actor, doc)
    if (
        doc.extraction.get("extractor") != "python-source-v1"
        or source_bytes(doc.extraction["pages"]) != raw
    ):
        raise flow.WorkflowError(409, "Coding source integrity check failed")
    answers, sources = [], {}
    for page in doc.extraction["pages"]:
        code, qid = page["text"], page["question_id"]
        answers.append(
            TypedAnswer(
                question_id=qid, status="answered" if code.strip() else "missing", text=code
            )
        )
        refs = (
            [{"page": page["number"], "text_start": 0, "text_end": len(code), "excerpt": code}]
            if code
            else []
        )
        sources[qid] = {
            "kind": "code",
            "document_id": str(doc.id),
            "file_sha256": doc.request_hash,
            "page_count": len(doc.extraction["pages"]),
            "references": refs,
            "flags": [],
            "mapping_mode": "automatic",
            "human_verified": False,
            "automatic_exam_id": str(job.id),
            "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
        }
    doc.confirmation = {"mode": "automatic-code", "job_id": str(job.id)}
    doc.confirmation_hash = flow.digest(doc.confirmation)
    result = flow.add_submission(
        session,
        actor,
        doc.assignment_id,
        SubmissionCreate(
            pseudonym=job.pseudonym, idempotency_key=f"automatic:{job.id}", answers=answers
        ),
        source_document=doc,
        source_references=sources,
        automatic_mapping=True,
    )
    return UUID(result["id"])


def saved_tests(session, actor, assignment_id, rubric_id):
    assignment = flow.assignment_access(session, actor, assignment_id, instructor=True)
    rubric = flow.rubric_access(session, actor, rubric_id)
    if rubric.assignment_id != assignment.id:
        raise flow.WorkflowError(404, "Rubric not found")
    rows = session.scalars(
        select(AutomaticExam)
        .join(
            DocumentUpload,
            (DocumentUpload.id == AutomaticExam.document_id)
            & (DocumentUpload.tenant_id == AutomaticExam.tenant_id),
        )
        .where(
            AutomaticExam.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == assignment.id,
            DocumentUpload.rubric_version_id == rubric.id,
        )
        .order_by(AutomaticExam.created_at.desc())
    )
    for job in rows:
        if (job.options or {}).get("model_profile") == "coding-economy":
            return {"tests": ((job.options or {}).get("coding") or {}).get("tests", [])}
    return {"tests": []}
