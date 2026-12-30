"""Read-only testing reports from the durable usage ledger, with explicit attribution."""

import csv
import io
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, or_, select

from backend.app.models import (
    Assignment,
    Attempt,
    Course,
    DocumentUpload,
    Membership,
    ProviderCall,
    RubricAIRequest,
    RubricImport,
    Run,
    RunSubmission,
    Submission,
    TranscriptionRequest,
)
from backend.app.services import workflow as flow

STAGES = ("grading", "transcription", "rubric_setup")
NOTE = (
    "USD estimates use each call's saved pricing and reported tokens, not provider invoices. "
    "Unknown usage stays unknown; held reservations are not confirmed charges. "
    "Paper totals include attributed calls only; shared setup and unallocated calls stay separate. "
    "Local extraction, manual review, hardware, hosting and human time are not API charges."
)


def paper_totals(session, tenant_id, submission_id):
    own_runs = select(RunSubmission.run_id).where(
        RunSubmission.tenant_id == tenant_id,
        RunSubmission.submission_id == submission_id,
    )
    single_runs = (
        select(RunSubmission.run_id)
        .where(RunSubmission.tenant_id == tenant_id, RunSubmission.run_id.in_(own_runs))
        .group_by(RunSubmission.run_id)
        .having(func.count() == 1)
    )
    attempt_calls = select(Attempt.provider_call_id).where(
        Attempt.tenant_id == tenant_id, Attempt.submission_id == submission_id
    )
    reading_ids = (
        select(TranscriptionRequest.id)
        .join(DocumentUpload, TranscriptionRequest.document_id == DocumentUpload.id)
        .where(DocumentUpload.tenant_id == tenant_id, DocumentUpload.submission_id == submission_id)
    )
    calls = list(
        session.scalars(
            select(ProviderCall).where(
                ProviderCall.tenant_id == tenant_id,
                or_(
                    ProviderCall.run_id.in_(single_runs),
                    ProviderCall.id.in_(attempt_calls),
                    ProviderCall.transcription_request_id.in_(reading_ids),
                ),
            )
        )
    )
    by_model = defaultdict(lambda: {"known": Decimal(0), "held": Decimal(0), "calls": 0})
    for call in calls:
        group = by_model[call.model]
        group["known"] += call.usage_cost_usd or Decimal(0)
        group["held"] += call.reserved_usd if call.usage_cost_usd is None else Decimal(0)
        group["calls"] += 1
    return {
        "known_cost_usd": str(sum((c.usage_cost_usd or Decimal(0) for c in calls), Decimal(0))),
        "held_cost_usd": str(
            sum((c.reserved_usd for c in calls if c.usage_cost_usd is None), Decimal(0))
        ),
        "cost_basis": "usage_price_estimate",
        "shared_rubric_setup_included": False,
        "by_model": [
            {
                "model": model,
                "known_cost_usd": str(values["known"]),
                "held_cost_usd": str(values["held"]),
                "calls": values["calls"],
            }
            for model, values in sorted(by_model.items())
        ],
    }


def money(value):
    return format(Decimal(value).quantize(Decimal("0.000000001")), "f")


def totals(calls):
    known = sum(
        (Decimal(c["usage_estimate_usd"]) for c in calls if c["usage_estimate_usd"] is not None),
        Decimal(0),
    )
    held = sum((Decimal(c["held_usd"]) for c in calls), Decimal(0))
    unknown = sum(c["usage_estimate_usd"] is None for c in calls)
    return {
        "known_cost_usd": money(known),
        "total_estimated_usd": None if unknown else money(known),
        "held_usd": money(held),
        "budget_exposure_usd": money(known + held),
        "unresolved_calls": unknown,
        "call_count": len(calls),
        "failed_calls": sum(c["status"] == "FAILED" for c in calls),
        "cost_basis": "token_usage_estimate" if calls else "no_provider_calls",
    }


def tokens(usage, name, details=None):
    value = (
        (usage or {}).get(name) if details is None else ((usage or {}).get(details) or {}).get(name)
    )
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def assignment_report(session, actor, identifier):
    assignment = flow.assignment_access(session, actor, identifier, instructor=True)

    def scoped(model):
        return select(model).where(model.tenant_id == actor.tenant_id)

    runs = list(session.scalars(scoped(Run).where(Run.assignment_id == assignment.id)))
    papers = list(
        session.scalars(
            scoped(Submission)
            .where(Submission.assignment_id == assignment.id)
            .order_by(Submission.created_at, Submission.id)
        )
    )
    documents = list(
        session.scalars(scoped(DocumentUpload).where(DocumentUpload.assignment_id == assignment.id))
    )
    imports = list(
        session.scalars(scoped(RubricImport).where(RubricImport.assignment_id == assignment.id))
    )
    run_ids, document_ids, import_ids = (
        [r.id for r in runs],
        [d.id for d in documents],
        [i.id for i in imports],
    )
    rubric_requests = list(
        session.scalars(scoped(RubricAIRequest).where(RubricAIRequest.import_id.in_(import_ids)))
    )
    transcription_requests = list(
        session.scalars(
            scoped(TranscriptionRequest).where(TranscriptionRequest.document_id.in_(document_ids))
        )
    )
    rubric_ids, transcription_ids = (
        [r.id for r in rubric_requests],
        [r.id for r in transcription_requests],
    )
    calls = list(
        session.scalars(
            scoped(ProviderCall)
            .where(
                or_(
                    ProviderCall.run_id.in_(run_ids),
                    ProviderCall.rubric_request_id.in_(rubric_ids),
                    ProviderCall.transcription_request_id.in_(transcription_ids),
                )
            )
            .order_by(ProviderCall.created_at, ProviderCall.id)
        )
    )
    paper_ids = {p.id for p in papers}
    memberships, attempt_papers = defaultdict(set), defaultdict(set)
    for row in session.scalars(scoped(RunSubmission).where(RunSubmission.run_id.in_(run_ids))):
        if row.submission_id in paper_ids:
            memberships[row.run_id].add(row.submission_id)
    for attempt in session.scalars(scoped(Attempt).where(Attempt.run_id.in_(run_ids))):
        if attempt.submission_id in paper_ids and attempt.provider_call_id is not None:
            attempt_papers[attempt.provider_call_id].add(attempt.submission_id)
    document_map = {d.id: d for d in documents}
    request_docs = {r.id: r.document_id for r in transcription_requests}
    records = []
    for call in calls:
        paper_id, attribution, stage = None, "shared_assignment_setup", "rubric_setup"
        if call.run_id is not None:
            stage, attribution = "grading", "unallocated_run"
            candidates = attempt_papers[call.id]
            if len(candidates) == 1 and candidates <= memberships[call.run_id]:
                paper_id, attribution = next(iter(candidates)), "saved_attempt"
            elif not candidates and len(memberships[call.run_id]) == 1:
                paper_id, attribution = next(iter(memberships[call.run_id])), "single_paper_run"
        elif call.transcription_request_id is not None:
            stage, attribution = "transcription", "unassigned_document"
            document = document_map[request_docs[call.transcription_request_id]]
            if document.submission_id in paper_ids:
                paper_id, attribution = document.submission_id, "confirmed_document"
        records.append(
            {
                "call_id": str(call.id),
                "assignment_id": str(assignment.id),
                "submission_id": str(paper_id) if paper_id else None,
                "run_id": str(call.run_id) if call.run_id else None,
                "stage": stage,
                "operation_phase": call.pricing.get("operation_phase", stage),
                "input_image_tokens": tokens(call.usage, "image_tokens", "input_tokens_details"),
                "input_text_tokens": tokens(call.usage, "text_tokens", "input_tokens_details"),
                "elapsed_seconds": (call.finished_at - call.created_at).total_seconds()
                if call.finished_at
                else None,
                "attribution": attribution,
                "status": call.status,
                "model": call.response_model or call.model,
                "created_at": call.created_at.replace(
                    tzinfo=call.created_at.tzinfo or UTC
                ).isoformat(),
                "usage_estimate_usd": money(call.usage_cost_usd)
                if call.usage_cost_usd is not None
                else None,
                "held_usd": money(call.reserved_usd if call.usage_cost_usd is None else 0),
                "input_tokens": tokens(call.usage, "input_tokens"),
                "cached_input_tokens": tokens(call.usage, "cached_tokens", "input_tokens_details"),
                "output_tokens": tokens(call.usage, "output_tokens"),
                "reasoning_tokens": tokens(call.usage, "reasoning_tokens", "output_tokens_details"),
                "pricing_version": call.pricing.get("version"),
                "error_code": call.error_code,
            }
        )
    members_by_string = {str(key): value for key, value in memberships.items()}
    paper_rows = []
    for paper in papers:
        linked = [c for c in records if c["submission_id"] == str(paper.id)]
        unallocated = [
            c
            for c in records
            if c["attribution"] == "unallocated_run" and paper.id in members_by_string[c["run_id"]]
        ]
        modes = sorted({r.provider for r in runs if paper.id in memberships[r.id]})
        paper_rows.append(
            {
                "submission_id": str(paper.id),
                "pseudonym": paper.pseudonym,
                "status": paper.status,
                "run_count": sum(paper.id in memberships[r.id] for r in runs),
                "grading_modes": modes,
                "totals": totals(linked),
                "stages": {
                    stage: totals([c for c in linked if c["stage"] == stage]) for stage in STAGES
                },
                "unallocated_run_calls": len(unallocated),
                "shared_setup_included": False,
                "cost_allocation_complete": not unallocated,
            }
        )
    return {
        "assignment_id": str(assignment.id),
        "title": assignment.title,
        "status": assignment.status,
        "paper_count": len(papers),
        "run_count": len(runs),
        "totals": totals(records),
        "stages": {stage: totals([c for c in records if c["stage"] == stage]) for stage in STAGES},
        "unallocated_grading": totals(
            [c for c in records if c["attribution"] == "unallocated_run"]
        ),
        "unassigned_transcription": totals(
            [c for c in records if c["attribution"] == "unassigned_document"]
        ),
        "papers": paper_rows,
        "calls": records,
    }


def workspace_report(session, actor):
    member_courses = select(Membership.course_id).where(
        Membership.tenant_id == actor.tenant_id,
        Membership.user_id == actor.user_id,
        Membership.role.in_(["owner", "instructor"]),
    )
    courses = select(Course.id).where(
        Course.tenant_id == actor.tenant_id,
        or_(Course.owner_id == actor.user_id, Course.id.in_(member_courses)),
    )
    identifiers = session.scalars(
        select(Assignment.id)
        .where(
            Assignment.tenant_id == actor.tenant_id,
            Assignment.course_id.in_(courses),
        )
        .order_by(Assignment.created_at, Assignment.id)
    )
    assignments = [assignment_report(session, actor, identifier) for identifier in identifiers]
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "scope": "Assignments where the actor is course owner or instructor",
        "currency": "USD",
        "notes": NOTE,
        "totals": totals([c for a in assignments for c in a["calls"]]),
        "assignments": assignments,
    }


def csv_report(report, kind="assignments"):
    if kind not in {"assignments", "papers", "calls"}:
        raise ValueError("Unknown cost report")
    rows = []
    for assignment in report["assignments"]:
        identity = {
            "assignment_id": assignment["assignment_id"],
            "assignment_title": assignment["title"],
        }
        if kind == "assignments":
            rows.append(
                {
                    **identity,
                    "status": assignment["status"],
                    "paper_count": assignment["paper_count"],
                    "run_count": assignment["run_count"],
                    **assignment["totals"],
                    **{
                        stage + "_known_usd": assignment["stages"][stage]["known_cost_usd"]
                        for stage in STAGES
                    },
                    "unallocated_grading_known_usd": assignment["unallocated_grading"][
                        "known_cost_usd"
                    ],
                    "unassigned_transcription_known_usd": assignment["unassigned_transcription"][
                        "known_cost_usd"
                    ],
                }
            )
        elif kind == "papers":
            for paper in assignment["papers"]:
                rows.append(
                    {
                        **identity,
                        **{
                            k: v
                            for k, v in paper.items()
                            if k not in {"totals", "stages", "grading_modes"}
                        },
                        "grading_modes": ",".join(paper["grading_modes"]),
                        **{"attributed_" + k: v for k, v in paper["totals"].items()},
                        **{
                            stage + "_known_usd": paper["stages"][stage]["known_cost_usd"]
                            for stage in STAGES
                        },
                    }
                )
        else:
            rows.extend({**identity, **call} for call in assignment["calls"])
    # Stable headers also make empty new workspaces useful exports.
    headers = {
        "assignments": [
            "assignment_id",
            "assignment_title",
            "status",
            "paper_count",
            "run_count",
            "known_cost_usd",
            "total_estimated_usd",
            "held_usd",
            "budget_exposure_usd",
            "unresolved_calls",
            "call_count",
            "failed_calls",
            "cost_basis",
            *[s + "_known_usd" for s in STAGES],
            "unallocated_grading_known_usd",
            "unassigned_transcription_known_usd",
        ],
        "papers": [
            "assignment_id",
            "assignment_title",
            "submission_id",
            "pseudonym",
            "status",
            "run_count",
            "unallocated_run_calls",
            "shared_setup_included",
            "cost_allocation_complete",
            "grading_modes",
            *["attributed_" + k for k in totals([])],
            *[s + "_known_usd" for s in STAGES],
        ],
        "calls": [
            "assignment_id",
            "assignment_title",
            "call_id",
            "submission_id",
            "run_id",
            "stage",
            "operation_phase",
            "input_image_tokens",
            "input_text_tokens",
            "elapsed_seconds",
            "attribution",
            "status",
            "model",
            "created_at",
            "usage_estimate_usd",
            "held_usd",
            "input_tokens",
            "cached_input_tokens",
            "output_tokens",
            "reasoning_tokens",
            "pricing_version",
            "error_code",
        ],
    }[kind]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=headers)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: flow.safe_cell(v) if isinstance(v, str) else v for k, v in row.items()})
    return output.getvalue()
