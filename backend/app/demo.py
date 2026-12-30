"""Exercise the real offline services against a migrated local database."""

import argparse
import json
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.config import get_settings
from backend.app.db import get_engine
from backend.app.domain.requests import AssignmentCreate, ReviewResolve, RunCreate, SubmissionCreate
from backend.app.domain.rubric import Rubric
from backend.app.seed import COURSE_ID, FIXTURES, seed
from backend.app.services import workflow as flow


def run_demo(output: Path, *, pdf: bool = False) -> dict:
    settings = get_settings()
    if settings.app_env != "development" or not settings.dev_auth_enabled:
        raise ValueError("Demo is available only in local development")
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    with Session(get_engine()) as session:
        seed(session)
        assignment = flow.create_assignment(
            session,
            actor,
            AssignmentCreate(
                course_id=COURSE_ID,
                title="Offline PDF demo quiz" if pdf else "Offline demo quiz",
                max_points="10",
            ),
        )
        assignment_id = UUID(assignment["id"])
        draft = flow.create_rubric(
            session,
            actor,
            assignment_id,
            Rubric.model_validate_json((FIXTURES / "rubric.json").read_text()),
        )
        rubric_id = UUID(draft["id"])
        flow.approve_rubric(session, actor, rubric_id, draft["revision"])
        sample = json.loads((FIXTURES / "submission.json").read_text())
        sample.pop("synthetic")
        source_path = None
        if pdf:
            from backend.app.domain.documents import DocumentConfirmation
            from backend.app.services import documents
            from backend.app.synthetic_pdf import typed_pdf

            raw = typed_pdf()
            source_path = output.parent / "typed-statistics.pdf"
            source_path.parent.mkdir(parents=True, exist_ok=True)
            source_path.write_bytes(raw)
            document = documents.upload(session, actor, assignment_id, raw, str(uuid4()))
            submission = documents.confirm(
                session,
                actor,
                UUID(document["id"]),
                DocumentConfirmation(
                    expected_revision=document["revision"],
                    confirmed=True,
                    pseudonym=sample["pseudonym"],
                    idempotency_key=str(uuid4()),
                    answers=document["suggested_answers"],
                    page_reviews=[
                        {"page": p["number"], "status": "checked"}
                        for p in document["extraction"]["pages"]
                    ],
                ),
            )
        else:
            submission = flow.add_submission(
                session,
                actor,
                assignment_id,
                SubmissionCreate(**sample, idempotency_key=str(uuid4())),
            )
        identifier = UUID(submission["id"])
        run = flow.create_run(
            session,
            actor,
            assignment_id,
            RunCreate(
                rubric_version_id=rubric_id,
                submission_ids=[identifier],
                idempotency_key=str(uuid4()),
            ),
        )
        original = flow.grades_view(session, actor, identifier)
        review = next(q["review"] for q in original["questions"] if q["review"])
        resolved = flow.resolve_review(
            session,
            actor,
            UUID(review["id"]),
            ReviewResolve(
                expected_revision=review["revision"],
                reason="Synthetic demo: correct coverage idea, contradictory interpretation",
                criteria=[
                    {"id": "concept", "points": "3"},
                    {"id": "interpretation", "points": "1"},
                ],
            ),
        )
        approved = flow.approve_submission(session, actor, identifier, resolved["revision"])
        content = flow.export_run(session, actor, UUID(run["id"]), str(uuid4()))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content)
    return {
        "assignment_id": str(assignment_id),
        "submission_id": str(identifier),
        "run_id": run["id"],
        "approved_total": approved["total"],
        "actual_api_cost_usd": "0.00",
        "simulated": True,
        "csv": str(output),
        "input_mode": "pdf" if pdf else "paste",
        "source_pdf": str(source_path) if source_path else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".local/demo/approved-grades.csv"))
    parser.add_argument(
        "--pdf", action="store_true", help="Exercise synthetic PDF ingestion and mapping"
    )
    args = parser.parse_args()
    print(json.dumps(run_demo(args.output, pdf=args.pdf), indent=2))
