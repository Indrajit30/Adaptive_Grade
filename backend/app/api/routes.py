import json
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor, require_course
from backend.app.db import get_session
from backend.app.domain.requests import (
    AssignmentCreate,
    AssignmentEdit,
    CourseCreate,
    ExportCreate,
    ReviewOpen,
    ReviewResolve,
    Revision,
    RubricEdit,
    RunCreate,
    SubmissionCreate,
    WorkspaceDelete,
    WorkspaceEdit,
)
from backend.app.domain.rubric import Contract, Rubric
from backend.app.models import (
    Assignment,
    Course,
    Decision,
    GradingJob,
    Membership,
    Review,
    RubricVersion,
    Submission,
)
from backend.app.seed import FIXTURES
from backend.app.services import paper_archives
from backend.app.services import workflow as flow

router = APIRouter(prefix="/api/v1")


@router.get("/demo-fixtures")
def demo_fixtures(actor: Actor = Depends(get_actor)):
    return {
        "rubric": json.loads((FIXTURES / "rubric.json").read_text()),
        "submission": json.loads((FIXTURES / "submission.json").read_text()),
    }


class CourseSummary(Contract):
    id: UUID
    title: str
    revision: int


@router.post("/courses", response_model=CourseSummary, status_code=201)
def add_course(
    data: CourseCreate, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    return flow.create_course(session, actor, data)


@router.get("/courses", response_model=list[CourseSummary])
def list_courses(
    actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
) -> list[CourseSummary]:
    member_courses = select(Membership.course_id).where(
        Membership.tenant_id == actor.tenant_id, Membership.user_id == actor.user_id
    )
    courses = session.scalars(
        select(Course)
        .where(
            Course.tenant_id == actor.tenant_id,
            Course.deleted_at.is_(None),
            (Course.owner_id == actor.user_id) | Course.id.in_(member_courses),
        )
        .order_by(Course.created_at, Course.id)
        .limit(100)
    )
    return [
        CourseSummary(id=course.id, title=course.title, revision=course.revision)
        for course in courses
    ]


@router.get("/courses/{course_id}", response_model=CourseSummary)
def read_course(
    course_id: UUID,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
) -> CourseSummary:
    course = require_course(session, actor, course_id)
    return CourseSummary(id=course.id, title=course.title, revision=course.revision)


@router.patch("/courses/{course_id}")
def rename_course(
    course_id: UUID,
    data: WorkspaceEdit,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.workspace_management import edit_course

    return edit_course(session, actor, course_id, data)


@router.delete("/courses/{course_id}")
def delete_course(
    course_id: UUID,
    data: WorkspaceDelete,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.workspace_management import remove

    return remove(session, actor, course_id, data, course=True)


@router.patch("/assignments/{assignment_id}")
def edit_assessment(
    assignment_id: UUID,
    data: AssignmentEdit,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.workspace_management import edit_assignment

    return edit_assignment(session, actor, assignment_id, data)


@router.delete("/assignments/{assignment_id}")
def delete_assessment(
    assignment_id: UUID,
    data: WorkspaceDelete,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.workspace_management import remove

    return remove(session, actor, assignment_id, data)


@router.get("/assignments")
def assignments(
    course_id: UUID,
    include_archived: bool = False,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    require_course(session, actor, course_id)
    rows = session.scalars(
        select(Assignment)
        .where(
            Assignment.tenant_id == actor.tenant_id,
            Assignment.course_id == course_id,
            Assignment.deleted_at.is_(None),
            True if include_archived else Assignment.status != "ARCHIVED",
        )
        .order_by(Assignment.created_at, Assignment.id)
        .offset(offset)
        .limit(limit)
    )
    return [flow.assignment_view(row) for row in rows]


@router.post("/assignments", status_code=201)
def new_assignment(
    data: AssignmentCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.create_assignment(session, actor, data)


@router.get("/assignments/{assignment_id}")
def assignment_detail(
    assignment_id: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    assignment = flow.assignment_access(session, actor, assignment_id)
    rubrics = session.scalars(
        select(RubricVersion)
        .where(
            RubricVersion.tenant_id == actor.tenant_id,
            RubricVersion.assignment_id == assignment.id,
        )
        .order_by(RubricVersion.version_no.desc())
    )
    submissions = list(
        session.scalars(
            select(Submission)
            .where(
                Submission.tenant_id == actor.tenant_id,
                Submission.assignment_id == assignment.id,
                Submission.id.not_in(paper_archives.submission_ids(actor.tenant_id)),
            )
            .order_by(Submission.created_at.desc())
            .limit(100)
        )
    )
    jobs = session.execute(
        select(GradingJob.submission_id, GradingJob.run_id)
        .where(
            GradingJob.tenant_id == actor.tenant_id,
            GradingJob.submission_id.in_([row.id for row in submissions]),
        )
        .order_by(GradingJob.created_at.desc(), GradingJob.id.desc())
    )
    saved_runs = {}
    for paper_id, run_id in jobs:
        saved_runs.setdefault(paper_id, str(run_id))
    return {
        **flow.assignment_view(assignment),
        "rubrics": [flow.rubric_view(row) for row in rubrics],
        "submissions": [
            {**flow.submission_view(row, session), "grading_run_id": saved_runs.get(row.id)}
            for row in submissions
        ],
    }


@router.post("/assignments/{assignment_id}/rubrics", status_code=201)
def new_rubric(
    assignment_id: UUID,
    data: Rubric,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.create_rubric(session, actor, assignment_id, data)


@router.patch("/rubrics/{rubric_id}")
def update_rubric(
    rubric_id: UUID,
    data: RubricEdit,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.edit_rubric(session, actor, rubric_id, data.expected_revision, data.rubric)


@router.post("/rubrics/{rubric_id}/approve")
def lock_rubric(
    rubric_id: UUID,
    data: Revision,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.approve_rubric(session, actor, rubric_id, data.expected_revision)


@router.post("/assignments/{assignment_id}/submissions", status_code=201)
def new_submission(
    assignment_id: UUID,
    data: SubmissionCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.add_submission(session, actor, assignment_id, data)


@router.post("/assignments/{assignment_id}/runs", status_code=202)
def new_run(
    assignment_id: UUID,
    data: RunCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.create_run(session, actor, assignment_id, data)


@router.get("/runs/{run_id}")
def run_detail(
    run_id: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    return flow.run_view(session, flow.run_access(session, actor, run_id))


@router.get("/submissions/{submission_id}/grades")
def grades(
    submission_id: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    return flow.grades_view(session, actor, submission_id)


@router.get("/reviews")
def reviews(
    assignment_id: UUID,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    flow.assignment_access(session, actor, assignment_id)
    rows = session.execute(
        select(Review, Decision.submission_id)
        .join(
            Decision,
            (Decision.id == Review.decision_id) & (Decision.tenant_id == Review.tenant_id),
        )
        .join(
            Submission,
            (Submission.id == Decision.submission_id)
            & (Submission.tenant_id == Decision.tenant_id),
        )
        .where(
            Submission.assignment_id == assignment_id,
            Review.tenant_id == actor.tenant_id,
            Review.status == "OPEN",
        )
        .order_by(Review.created_at, Review.id)
        .offset(offset)
        .limit(limit)
    )
    return [
        {
            "id": str(review.id),
            "submission_id": str(identifier),
            "reason": review.reason,
            "revision": review.revision,
        }
        for review, identifier in rows
    ]


@router.post("/reviews/{review_id}/resolve")
def resolve(
    review_id: UUID,
    data: ReviewResolve,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.resolve_review(session, actor, review_id, data)


@router.post("/submissions/{submission_id}/approve")
def final_approval(
    submission_id: UUID,
    data: Revision,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.approve_submission(session, actor, submission_id, data.expected_revision)


@router.post("/submissions/{submission_id}/questions/{question_id}/reviews")
def request_review(
    submission_id: UUID,
    question_id: str,
    data: ReviewOpen,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return flow.open_review(
        session, actor, submission_id, question_id, data.expected_revision, data.reason
    )


@router.post("/runs/{run_id}/exports")
def export(
    run_id: UUID,
    data: ExportCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return Response(
        flow.export_run(session, actor, run_id, data.idempotency_key),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="approved-grades.csv"'},
    )


@router.get("/assignments/{assignment_id}/approved-grades.csv")
def approved_grades_csv(
    assignment_id: UUID,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return Response(
        flow.approved_assignment_csv(session, actor, assignment_id),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="approved-grades.csv"',
            "Cache-Control": "private, no-store",
        },
    )
