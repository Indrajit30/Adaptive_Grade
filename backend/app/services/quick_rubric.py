"""Use an uploaded marking scheme as supplied, without inventing human checks."""

from uuid import UUID

from sqlalchemy import select

from backend.app.domain.rubric import Rubric
from backend.app.models import RubricVersion, Submission
from backend.app.services import rubric_imports
from backend.app.services import workflow as flow


def use_upload(session, actor, assignment_id, import_id, *, expected_max_points=None):
    assignment = flow.assignment_access(session, actor, assignment_id, write=True, instructor=True)
    if expected_max_points is not None and assignment.max_points != expected_max_points:
        raise flow.WorkflowError(
            409, "Total marks changed. Reload the assignment before saving the rubric."
        )
    source = rubric_imports.access(session, actor, import_id)
    if source.assignment_id != assignment.id:
        raise flow.WorkflowError(404, "Marking scheme not found")
    approved = list(
        session.scalars(
            select(RubricVersion)
            .where(
                RubricVersion.tenant_id == actor.tenant_id,
                RubricVersion.assignment_id == assignment.id,
                RubricVersion.state == "APPROVED",
            )
            .order_by(RubricVersion.version_no.desc())
        )
    )
    for row in approved:
        if (row.content.get("source") or {}).get("sha256") == source.request_hash:
            return flow.rubric_view(row)
    from backend.app.services.documents import original_bytes

    original_bytes(session, actor, source)
    proposal = rubric_imports.propose(source.extraction, assignment.max_points)
    if proposal["rubric"] is None or set(proposal["flags"]) - {"ASSIGNMENT_TOTAL_MISMATCH"}:
        raise flow.WorkflowError(
            422,
            "Could not identify every question’s expected answer and marks. "
            "For a short answer key, use one entry per line, such as Q1) a 1 mark. "
            "For detailed rubrics, give the question total and each criterion’s marks in brackets. "
            "No grading has started.",
        )
    value = proposal["rubric"]
    value["unresolved_flags"] = [
        flag for flag in value["unresolved_flags"] if flag != "SOURCE_REVIEW_REQUIRED"
    ]
    value["source"] = {
        "document_id": str(source.id),
        "sha256": source.request_hash,
        "reviewed": False,
        "references": proposal["references"],
    }
    rubric = Rubric.model_validate(value)
    if expected_max_points is not None and rubric.max_points != expected_max_points:
        raise flow.WorkflowError(
            422,
            f"The rubric totals {rubric.max_points:g} marks, "
            f"but you entered {expected_max_points:g}. "
            "Check the total or rubric before continuing.",
        )
    if rubric.max_points != assignment.max_points:
        existing = session.scalar(
            select(Submission.id)
            .where(
                Submission.tenant_id == actor.tenant_id, Submission.assignment_id == assignment.id
            )
            .limit(1)
        )
        if approved or existing:
            raise flow.WorkflowError(409, "Use a new assignment for a different total mark.")
        previous = assignment.max_points
        assignment.max_points = rubric.max_points
        flow.audit(
            session,
            actor,
            "assignment.marking_scheme_total",
            assignment.id,
            "Set unused assignment total from the uploaded marking scheme",
            previous=str(previous),
            maximum=str(rubric.max_points),
        )
        session.commit()
    result = flow.create_rubric(session, actor, assignment.id, rubric)
    return flow.approve_rubric(
        session, actor, UUID(result["id"]), result["revision"], automatic_input=True
    )
