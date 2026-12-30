"""Local marking-scheme extraction. Suggestions never invent missing mark allocations."""

import hashlib
import re
from decimal import Decimal

from sqlalchemy import select

from backend.app.domain.rubric import Rubric
from backend.app.models import File, RubricImport
from backend.app.services import workflow as flow
from backend.app.services.documents import original_bytes, source_reference
from backend.app.services.pdf_parser import run_pdf_worker
from backend.app.storage.local import LocalStorage

# Parse explicit allocations only; never infer missing answers or marks.
HEADING = re.compile(r"^\s*(?:Question\s+|Q\s*)(\d+(?:[.][A-Za-z0-9]+)*)\s*[:.)-]?\s*(.*)$", re.I)
MARKS = re.compile(r"[\[(]\s*(\d+(?:\.\d{1,2})?)\s*(?:marks?|points?)\s*[\])]", re.I)
PART = re.compile(r"^\s*\([a-z]\)\s+", re.I)
OPEN_MARKS = re.compile(r"[\[(]\s*\d+(?:\.\d{1,2})?\s*$")
CLOSE_MARKS = re.compile(r"\s*(?:marks?|points?)\s*[\])]\s*", re.I)
TRAILING_MARKS = re.compile(r"^(.+?)\s+(\d+(?:\.\d{1,2})?)\s*(?:marks?|points?)\s*$", re.I)
MARK_WORDS = re.compile(r"\d+(?:\.\d+)?\s*(?:marks?|points?)\b", re.I)
PARSER_VERSION = "explicit-marks-v3"


def marking_lines(lines):
    """Join only explicit wrapped mark annotations; retain original citation offsets."""
    result = []
    for line in lines:
        if result and OPEN_MARKS.search(result[-1]) and CLOSE_MARKS.fullmatch(line):
            result[-1] += " " + line.strip()
        elif (
            result
            and MARKS.fullmatch(line.strip())
            and result[-1].strip()
            and not MARKS.search(result[-1])
            and not HEADING.fullmatch(result[-1])
        ):
            result[-1] += " " + line.strip()
        else:
            result.append(line)
    return result


def propose(extraction, maximum):
    sections, current, flags = [], None, []
    for page in extraction["pages"]:
        for line in page["lines"]:
            heading = HEADING.fullmatch(line["text"])
            if heading:
                current = {"id": "Q" + heading[1], "heading": heading[2], "lines": [], "refs": []}
                sections.append(current)
            if current:
                current["lines"].append(line["text"])
                current["refs"].append(
                    {"page": page["number"], "start": line["start"], "end": line["end"]}
                )
    questions, references = [], []
    if not sections:
        flags.append("NO_RECOGNIZED_QUESTION_HEADINGS")
    for section in sections:
        lines = marking_lines(section["lines"])
        # A one-line answer key provides both the reference and its full allocation.
        # Keep original text and citation offsets, including unbracketed "1 mark".
        heading = section["heading"]
        simple = TRAILING_MARKS.fullmatch(heading)
        heading_marks = MARKS.findall(heading)
        single_line = len([line for line in lines if line.strip()]) == 1
        answer, amount = None, None
        if single_line and len(MARK_WORDS.findall(heading)) == 1:
            if len(heading_marks) == 1:
                answer = MARKS.sub("", heading).strip(" -:;\t")
                amount = heading_marks[0]
            elif simple and not re.search(r"[-−]\s*$", simple[1]):
                answer, amount = simple[1].strip(), simple[2]
        if answer and amount and Decimal(amount) > 0:
            entry = {
                "id": section["id"],
                "type": "text",
                "prompt": "",
                "reference_answer": "\n".join(section["lines"]),
                "max_points": amount,
                "criteria": [
                    {"id": "c1", "description": answer, "max_points": amount, "increment": "0.01"}
                ],
            }
            if re.fullmatch(r"[A-Za-z]", answer):
                entry.update(type="mcq", expected={"choice": answer.upper()})
            questions.append(entry)
            references.extend({"question_id": section["id"], **ref} for ref in section["refs"])
            continue
        totals = MARKS.findall(lines[0])
        criteria = []
        part_start = None
        for index, line in enumerate(lines[1:], start=1):
            if PART.match(line):
                part_start = index
            marks = MARKS.findall(line)
            if len(marks) > 1 or (marks and Decimal(marks[0]) == 0):
                flags.append(f"{section['id']}:AMBIGUOUS_CRITERION_MARKS")
            if len(marks) == 1 and Decimal(marks[0]) > 0:
                description = MARKS.sub(
                    "", " ".join(lines[part_start : index + 1]) if part_start is not None else line
                ).strip(" -:;\t")
                if description:
                    criteria.append(
                        {
                            "id": f"c{len(criteria) + 1}",
                            "description": description,
                            "max_points": marks[0],
                            "increment": "0.01",
                        }
                    )
                else:
                    flags.append(f"{section['id']}:MANUAL_MARK_ALLOCATION_REQUIRED")
            if marks:
                part_start = None
        if len(totals) != 1 or not criteria:
            flags.append(f"{section['id']}:MANUAL_MARK_ALLOCATION_REQUIRED")
            continue
        if sum((Decimal(c["max_points"]) for c in criteria), Decimal(0)) != Decimal(totals[0]):
            flags.append(f"{section['id']}:CRITERION_TOTAL_MISMATCH")
            continue
        reference = "\n".join(section["lines"])
        if len(reference) > 20000:
            flags.append(f"{section['id']}:SECTION_TOO_LONG")
            continue
        questions.append(
            {
                "id": section["id"],
                "type": "text",
                "prompt": "",
                "reference_answer": reference,
                "max_points": totals[0],
                "criteria": criteria,
            }
        )
        references.extend({"question_id": section["id"], **ref} for ref in section["refs"])
    rubric = None
    # Never silently omit questions whose allocations could not be understood.
    if not flags:
        try:
            candidate = Rubric(
                max_points=sum((Decimal(q["max_points"]) for q in questions), Decimal(0)),
                questions=questions,
                unresolved_flags=["SOURCE_REVIEW_REQUIRED"],
            )
            if candidate.max_points != maximum:
                flags.append("ASSIGNMENT_TOTAL_MISMATCH")
            rubric = candidate.model_dump(mode="json")
        except ValueError:
            flags.append("INVALID_OR_DUPLICATE_QUESTION_STRUCTURE")
    return {
        "parser": PARSER_VERSION,
        "rubric": rubric,
        "references": references,
        "flags": flags,
        "review_notes": [
            "Check every page against the original, including tables and images.",
            "Confirm question types, text, reference answers and criterion allocations.",
            "The 0.01 mark increment is an editable placeholder; confirm permitted increments.",
            "Set dependencies, tolerances and grading policy explicitly before approval.",
        ],
    }


def access(session, actor, identifier):
    row = flow.scoped(session, actor, RubricImport, identifier)
    flow.assignment_access(session, actor, row.assignment_id)
    return row


def view(row, *, maximum=None):
    result = {
        "id": str(row.id),
        "sha256": row.request_hash,
        "source_mime": row.extraction.get("source_mime", "application/pdf"),
        "extraction": row.extraction,
        "proposal": row.proposal,
        "ai_enabled": flow.get_settings().live_api_enabled,
        "ai_model": flow.get_settings().openai_model,
        "ai_request_limit_usd": str(flow.get_settings().run_budget_usd),
    }
    # Old imports are append-only. Offer a fresh, unsaved reading without rewriting history.
    if maximum is not None and row.proposal.get("parser") != PARSER_VERSION:
        result["current_proposal"] = propose(row.extraction, maximum)
    return result


def upload(session, actor, assignment_id, content, key, mime="application/pdf"):
    assignment = flow.assignment_access(session, actor, assignment_id, write=True)
    settings = flow.get_settings()
    if not key or len(key) > 120:
        raise flow.WorkflowError(422, "Upload requires an idempotency key of 1–120 characters")
    if len(content) > settings.max_upload_bytes:
        raise flow.WorkflowError(413, "PDF exceeds the upload size limit")
    if mime not in {"application/pdf", "text/plain"}:
        raise flow.WorkflowError(415, "Upload a PDF or UTF-8 text marking scheme")
    if mime == "application/pdf" and not content.startswith(b"%PDF-"):
        raise flow.WorkflowError(415, "Upload a PDF file with valid PDF magic bytes")
    sha = hashlib.sha256(content).hexdigest()
    old = session.scalar(
        select(RubricImport).where(
            RubricImport.tenant_id == actor.tenant_id,
            RubricImport.assignment_id == assignment_id,
            RubricImport.idempotency_key == key,
        )
    )
    if old:
        if old.request_hash != sha or flow.scoped(session, actor, File, old.file_id).mime != mime:
            raise flow.WorkflowError(409, "Idempotency key was used for a different PDF")
        return view(old, maximum=assignment.max_points)
    extraction = run_pdf_worker(content, settings, source_type=mime)
    saved = LocalStorage(settings.storage_root, settings.max_upload_bytes).put(
        actor.tenant_id, assignment.course_id, content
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
    row = RubricImport(
        tenant_id=actor.tenant_id,
        assignment_id=assignment.id,
        file_id=file.id,
        idempotency_key=key,
        request_hash=sha,
        extraction=extraction,
        proposal=propose(extraction, assignment.max_points),
    )
    session.add(row)
    session.flush()
    flow.audit(
        session,
        actor,
        "rubric_source.extracted",
        row.id,
        "Local marking-scheme extraction; human review required",
        sha256=sha,
    )
    session.commit()
    return view(row)


def validate_source(session, actor, assignment_id, rubric, *, approving=False):
    if rubric.source is None:
        return
    row = access(session, actor, rubric.source.document_id)
    if row.assignment_id != assignment_id or row.request_hash != rubric.source.sha256:
        raise flow.WorkflowError(422, "Rubric source does not match this assignment and PDF")
    original_bytes(session, actor, row)
    pages = {p["number"]: p for p in row.extraction["pages"]}
    ids = {q.id for q in rubric.questions}
    for ref in rubric.source.references:
        if ref.question_id not in ids or ref.page not in pages:
            raise flow.WorkflowError(422, "Rubric citation references an unknown question or page")
        source_reference(pages[ref.page], ref)

    from backend.app.services.rubric_ai import validate_link

    validate_link(session, actor, rubric.source, approving=approving)
