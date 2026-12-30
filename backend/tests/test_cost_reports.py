import csv
import io
import json
import stat
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.cost_report_cli import save_report
from backend.app.main import app
from backend.app.models import (
    Attempt,
    AuditEvent,
    Membership,
    ProviderCall,
    RubricAIRequest,
    Run,
    RunSubmission,
    TranscriptionRequest,
    User,
)
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, RUBRIC_ID
from backend.app.services import cost_reports
from backend.tests.test_documents import confirmation, make_pdf, upload_pdf
from backend.tests.test_documents import pdf_client as pdf_client
from backend.tests.test_rubric_imports import upload as upload_scheme
from backend.tests.test_workflow import approve, run, upload


def ledger_call(session, *, cost="0.010000000", status="SUCCEEDED", **owner):
    row = ProviderCall(
        tenant_id=get_settings().dev_tenant_id,
        billing_month="2026-12",
        model="saved-model",
        prompt_version="test-v1",
        input_hash="a" * 64,
        pricing={"version": "saved-pricing"},
        reserved_usd=Decimal("0.100000000"),
        usage_cost_usd=Decimal(cost) if cost is not None else None,
        status=status,
        usage={
            "input_tokens": 100,
            "output_tokens": 10,
            "input_tokens_details": {"cached_tokens": 50},
            "output_tokens_details": None,
        },
        result={"private_answer": "DO_NOT_EXPORT"},
        **owner,
    )
    session.add(row)
    session.flush()
    return row


def test_costs_include_setup_transcription_failed_calls_holds_and_exact_paper_attribution(
    pdf_client, session
):
    approve(pdf_client)
    first = upload(pdf_client, pseudonym="=formula-test", idempotency_key="first").json()["id"]
    second = upload(pdf_client, pseudonym="second", idempotency_key="second").json()["id"]
    response = run(pdf_client, first, submission_ids=[first, second])
    assert response.status_code == 202, response.text
    run_id = UUID(response.json()["id"])
    linked = ledger_call(session, run_id=run_id)
    original = session.scalar(select(Attempt).where(Attempt.submission_id == UUID(first)))
    for number in [2, 3]:
        session.add(
            Attempt(
                tenant_id=original.tenant_id,
                run_id=run_id,
                submission_id=UUID(first),
                question_id=original.question_id,
                attempt_no=number,
                provider="openai",
                model="saved-model",
                tier=1,
                prompt_version="test-v1",
                input_hash="a" * 64,
                provider_call_id=linked.id,
                result={"answer": "DO_NOT_EXPORT"},
            )
        )
    ledger_call(session, run_id=run_id, cost=None, status="UNCERTAIN")
    session.commit()
    scheme = upload_scheme(pdf_client).json()
    request = RubricAIRequest(
        tenant_id=get_settings().dev_tenant_id,
        import_id=UUID(scheme["id"]),
        requested_by=get_settings().dev_user_id,
        idempotency_key="setup",
        request_hash="b" * 64,
        model="saved-model",
        spend_cap_usd=Decimal(1),
        status="COMPLETED",
    )
    session.add(request)
    session.flush()
    ledger_call(session, rubric_request_id=request.id, cost="0.02")
    session.commit()
    doc = upload_pdf(pdf_client, make_pdf(image_only=True), key="ocr-source").json()
    third = pdf_client.post(
        f"/api/v1/documents/{doc['id']}/confirm", json=confirmation(doc)
    ).json()["id"]
    from backend.app.models import DocumentUpload

    document = session.get(DocumentUpload, UUID(doc["id"]))
    request = TranscriptionRequest(
        tenant_id=get_settings().dev_tenant_id,
        document_id=document.id,
        requested_by=get_settings().dev_user_id,
        crop_file_id=document.file_id,
        question_id="Q2",
        page=1,
        bbox=[0.1, 0.1, 0.8, 0.8],
        crop_metadata={},
        idempotency_key="ocr",
        request_hash="c" * 64,
        model="saved-model",
        spend_cap_usd=Decimal(1),
        status="FAILED",
    )
    session.add(request)
    session.flush()
    ledger_call(session, transcription_request_id=request.id, cost="0.03", status="FAILED")
    session.commit()
    count_before = session.scalar(select(func.count()).select_from(AuditEvent))
    response = pdf_client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}/costs")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    report = response.json()
    assert report["totals"]["known_cost_usd"] == "0.060000000"
    assert report["totals"]["total_estimated_usd"] is None
    assert report["totals"]["held_usd"] == "0.100000000"
    assert report["totals"]["budget_exposure_usd"] == "0.160000000"
    assert report["totals"]["call_count"] == 4  # Duplicate attempt links never duplicate cost.
    assert report["totals"]["failed_calls"] == 1
    assert report["stages"]["rubric_setup"]["known_cost_usd"] == "0.020000000"
    assert report["unallocated_grading"]["unresolved_calls"] == 1
    papers = {p["submission_id"]: p for p in report["papers"]}
    assert papers[first]["totals"]["known_cost_usd"] == "0.010000000"
    assert papers[third]["stages"]["transcription"]["known_cost_usd"] == "0.030000000"
    assert (
        not papers[first]["cost_allocation_complete"]
        and not papers[second]["cost_allocation_complete"]
    )
    assert all(not p["shared_setup_included"] for p in papers.values())
    call = next(c for c in report["calls"] if c["call_id"] == str(linked.id))
    assert call["attribution"] == "saved_attempt" and call["cached_input_tokens"] == 50
    assert call["reasoning_tokens"] is None and call["pricing_version"] == "saved-pricing"
    assert "DO_NOT_EXPORT" not in response.text
    assert session.scalar(select(func.count()).select_from(AuditEvent)) == count_before
    csv_response = pdf_client.get("/api/v1/testing/costs/papers.csv")
    assert csv_response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_response.text)))
    assert next(r for r in rows if r["submission_id"] == first)["pseudonym"] == "'=formula-test"
    assert "DO_NOT_EXPORT" not in csv_response.text


def test_failed_single_paper_call_survives_without_saved_grade_attempt(pdf_client, session):
    approve(pdf_client)
    paper = upload(pdf_client).json()["id"]
    row = Run(
        tenant_id=get_settings().dev_tenant_id,
        assignment_id=ASSIGNMENT_ID,
        rubric_version_id=RUBRIC_ID,
        idempotency_key="failed-run",
        spend_cap_usd=Decimal(1),
        provider="openai",
        status="FAILED",
    )
    session.add(row)
    session.flush()
    session.add(RunSubmission(tenant_id=row.tenant_id, run_id=row.id, submission_id=UUID(paper)))
    ledger_call(session, run_id=row.id, cost="0.005", status="FAILED")
    session.commit()
    report = pdf_client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}/costs").json()
    assert report["papers"][0]["totals"]["total_estimated_usd"] == "0.005000000"
    assert report["calls"][0]["attribution"] == "single_paper_run"
    assert report["totals"]["failed_calls"] == 1
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0


def test_draft_transcription_is_counted_before_submission_confirmation(pdf_client, session):
    approve(pdf_client)
    doc = upload_pdf(pdf_client).json()
    from backend.app.models import DocumentUpload

    document = session.get(DocumentUpload, UUID(doc["id"]))
    request = TranscriptionRequest(
        tenant_id=document.tenant_id,
        document_id=document.id,
        requested_by=get_settings().dev_user_id,
        crop_file_id=document.file_id,
        question_id="Q2",
        page=1,
        bbox=[0.1, 0.1, 0.8, 0.8],
        crop_metadata={},
        idempotency_key="pending-ocr",
        request_hash="c" * 64,
        model="saved-model",
        spend_cap_usd=Decimal(1),
        status="STARTED",
    )
    session.add(request)
    session.flush()
    ledger_call(session, transcription_request_id=request.id, cost=None, status="RESERVED")
    session.commit()
    report = pdf_client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}/costs").json()
    assert report["unassigned_transcription"]["held_usd"] == "0.100000000"
    assert report["totals"]["total_estimated_usd"] is None and not report["papers"]


def test_offline_and_empty_cost_exports_are_private_and_snapshots_have_no_secrets(
    pdf_client, tmp_path
):
    approve(pdf_client)
    paper = upload(pdf_client).json()["id"]
    assert run(pdf_client, paper).status_code == 202
    report = pdf_client.get("/api/v1/testing/costs").json()
    assert report["totals"]["total_estimated_usd"] == "0.000000000"
    assert report["assignments"][0]["papers"][0]["grading_modes"] == ["fake"]
    assert report["totals"]["cost_basis"] == "no_provider_calls"
    for kind in ["assignments", "papers", "calls"]:
        response = pdf_client.get(f"/api/v1/testing/costs/{kind}.csv")
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["content-disposition"].startswith("attachment;")
        assert "assignment_id" in response.text
    folder = save_report(report, tmp_path / "reports")
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert {p.name for p in folder.iterdir()} == {
        "costs.json",
        "assignments.csv",
        "papers.csv",
        "calls.csv",
    }
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in folder.iterdir())
    assert json.loads((folder / "costs.json").read_text()) == report
    text = "".join(p.read_text() for p in folder.iterdir())
    assert "OPENAI_API_KEY" not in text and "answer_text" not in text and "input_hash" not in text
    empty = {**report, "assignments": []}
    assert cost_reports.csv_report(empty, "papers").count("\n") == 1


@pytest.mark.parametrize("role", ["outsider", "viewer", "grader"])
def test_costs_require_tenant_and_instructor_access(pdf_client, session, role):
    tenant = get_settings().dev_tenant_id
    if role == "outsider":
        identity = Actor(uuid4(), get_settings().dev_user_id)
    else:
        user = User(tenant_id=tenant, display_name="Synthetic cost access")
        session.add(user)
        session.flush()
        session.add(Membership(tenant_id=tenant, course_id=COURSE_ID, user_id=user.id, role=role))
        session.commit()
        identity = Actor(tenant, user.id)
    app.dependency_overrides[get_actor] = lambda: identity
    assert pdf_client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}/costs").status_code in {403, 404}
    assert pdf_client.get("/api/v1/testing/costs").json()["assignments"] == []
