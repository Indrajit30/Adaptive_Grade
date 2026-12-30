import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.main import app
from backend.app.models import (
    Attempt,
    AuditEvent,
    CriterionScore,
    Decision,
    Membership,
    Question,
    User,
)
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, RUBRIC_ID, seed
from backend.app.services import workflow


@pytest.fixture
def client(session, monkeypatch, tmp_path):
    settings = get_settings().model_copy(update={"storage_root": tmp_path / "storage"})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    seed(session)
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def approve(client):
    response = client.post(f"/api/v1/rubrics/{RUBRIC_ID}/approve", json={"expected_revision": 1})
    assert response.status_code == 200, response.text
    return response.json()


def upload(client, **overrides):
    data = json.loads((Path("fixtures/synthetic/submission.json")).read_text())
    data.pop("synthetic")
    data["idempotency_key"] = "upload-demo"
    data.update(overrides)
    return client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/submissions", json=data)


def run(client, identifier, **overrides):
    data = {
        "rubric_version_id": str(RUBRIC_ID),
        "submission_ids": [identifier],
        "idempotency_key": "run-demo",
    }
    data.update(overrides)
    return client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/runs", json=data)


def ready_workflow(client):
    approve(client)
    response = upload(client)
    assert response.status_code == 201, response.text
    identifier = response.json()["id"]
    graded = run(client, identifier)
    assert graded.status_code == 202, graded.text
    assert graded.json()["status"] == "COMPLETED"
    grades = client.get(f"/api/v1/submissions/{identifier}/grades").json()
    return identifier, graded.json(), grades


def test_offline_demo_end_to_end(client, session):
    identifier, job, grades = ready_workflow(client)
    assert grades["status"] == "REVIEW_REQUIRED"
    assert grades["total"] is None
    assert [q["points"] for q in grades["questions"]] == ["2.00", "3.00", None]
    assert session.scalar(select(func.count()).select_from(CriterionScore)) == 4
    assert job["actual_cost_usd"] == "0.00"
    review = grades["questions"][2]["review"]
    assert len(client.get(f"/api/v1/reviews?assignment_id={ASSIGNMENT_ID}").json()) == 1
    payload = {
        "expected_revision": review["revision"],
        "reason": "Instructor resolved contradiction",
        "criteria": [{"id": "concept", "points": "3"}, {"id": "interpretation", "points": "1"}],
    }
    resolved = client.post(f"/api/v1/reviews/{review['id']}/resolve", json=payload)
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["total"] == "9.00"
    assert resolved.json()["status"] == "READY_FOR_APPROVAL"
    assert session.scalar(select(func.count()).select_from(Decision)) == 4
    original = session.scalar(select(Attempt).where(Attempt.provider == "fake"))
    assert original.result["criteria"][1]["points"] is None
    assert client.post(f"/api/v1/reviews/{review['id']}/resolve", json=payload).status_code == 409
    final = client.post(
        f"/api/v1/submissions/{identifier}/approve",
        json={"expected_revision": resolved.json()["revision"]},
    )
    assert final.status_code == 200, final.text
    response = client.post(
        f"/api/v1/runs/{job['id']}/exports", json={"idempotency_key": "export-1"}
    )
    assert response.status_code == 200, response.text
    assert "demo-001" in response.text and ",9.00,10.00,APPROVED" in response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "X-Request-ID" in response.headers
    replay = client.post(f"/api/v1/runs/{job['id']}/exports", json={"idempotency_key": "export-1"})
    assert replay.text == response.text
    actions = list(session.scalars(select(AuditEvent.action)))
    assert "review.resolved" in actions and "run.exported" in actions


def test_replay_keys_do_not_duplicate_results(client, session):
    identifier, job, _ = ready_workflow(client)
    assert upload(client).json()["id"] == identifier
    assert run(client, identifier).json()["id"] == job["id"]
    assert session.scalar(select(func.count()).select_from(Attempt)) == 3
    assert upload(client, pseudonym="different").status_code == 409
    assert run(client, identifier, spend_cap_usd="4").status_code == 409
    assert run(client, identifier, idempotency_key="different-run").status_code == 409


def test_approval_and_export_block_unresolved_and_unapproved(client):
    identifier, job, grades = ready_workflow(client)
    assert (
        client.post(
            f"/api/v1/submissions/{identifier}/approve",
            json={"expected_revision": grades["revision"]},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/runs/{job['id']}/exports", json={"idempotency_key": "blocked"}
        ).status_code
        == 409
    )


def test_unapproved_rubric_and_stale_edits(client, rubric_data):
    assert upload(client).status_code == 409
    edit_url = f"/api/v1/rubrics/{RUBRIC_ID}"
    payload = {"expected_revision": 1, "rubric": rubric_data}
    saved = client.patch(edit_url, json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 2
    assert client.patch(edit_url, json=payload).status_code == 409
    assert client.post(edit_url + "/approve", json={"expected_revision": 1}).status_code == 409
    assert client.post(edit_url + "/approve", json={"expected_revision": 2}).status_code == 200
    assert client.patch(edit_url, json={**payload, "expected_revision": 3}).status_code == 409
    version = client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/rubrics", json=rubric_data)
    assert version.status_code == 201, version.text
    assert version.json()["version_no"] == 2 and version.json()["state"] == "DRAFT"


@pytest.mark.parametrize("change", ["bounds", "increment", "missing", "duplicate", "reason"])
def test_review_validation(client, change):
    _, _, grades = ready_workflow(client)
    review = grades["questions"][2]["review"]
    payload = {
        "expected_revision": review["revision"],
        "reason": "Instructor checked source",
        "criteria": [{"id": "concept", "points": "3"}, {"id": "interpretation", "points": "1"}],
    }
    if change == "bounds":
        payload["criteria"][1]["points"] = "5"
    elif change == "increment":
        payload["criteria"][1]["points"] = "0.25"
    elif change == "missing":
        payload["criteria"].pop()
    elif change == "duplicate":
        payload["criteria"][1]["id"] = "concept"
    elif change == "reason":
        payload["reason"] = "   "
    response = client.post(f"/api/v1/reviews/{review['id']}/resolve", json=payload)
    assert response.status_code == 422, response.text


def test_missing_answer_stays_null_and_unknown_input_rejected(client):
    approve(client)
    invalid = upload(client, answers=[{"question_id": "Q99", "text": "hi"}])
    assert invalid.status_code == 422
    response = upload(client, answers=[{"question_id": "Q1", "status": "blank", "text": ""}])
    identifier = response.json()["id"]
    assert run(client, identifier).status_code == 202
    grades = client.get(f"/api/v1/submissions/{identifier}/grades").json()
    assert grades["questions"][0]["points"] == "0.00"
    assert grades["questions"][1]["points"] is None
    assert grades["questions"][1]["answer_status"] == "missing"


def test_all_workflow_resources_enforce_tenant(client):
    identifier, job, grades = ready_workflow(client)
    review = grades["questions"][2]["review"]
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), get_settings().dev_user_id)
    for path in [
        f"/assignments/{ASSIGNMENT_ID}",
        f"/runs/{job['id']}",
        f"/submissions/{identifier}/grades",
        f"/reviews?assignment_id={ASSIGNMENT_ID}",
    ]:
        assert client.get("/api/v1" + path).status_code == 404
    response = client.post(
        f"/api/v1/reviews/{review['id']}/resolve",
        json={
            "expected_revision": 1,
            "reason": "Not authorized",
            "criteria": [{"id": "concept", "points": "0"}],
        },
    )
    assert response.status_code == 404


def test_grader_and_viewer_cannot_release_marks(client, session):
    identifier, _, grades = ready_workflow(client)
    tenant = get_settings().dev_tenant_id
    user = User(tenant_id=tenant, display_name="Demo grader")
    session.add(user)
    session.flush()
    member = Membership(tenant_id=tenant, course_id=COURSE_ID, user_id=user.id, role="grader")
    session.add(member)
    session.commit()
    app.dependency_overrides[get_actor] = lambda: Actor(tenant, user.id)
    assert (
        client.post(
            f"/api/v1/submissions/{identifier}/approve",
            json={"expected_revision": grades["revision"]},
        ).status_code
        == 403
    )
    member.role = "viewer"
    session.commit()
    assert upload(client, idempotency_key="viewer").status_code == 404
    assert client.get(f"/api/v1/submissions/{identifier}/grades").status_code == 200


def test_attempts_decisions_and_audits_are_append_only(client, session):
    ready_workflow(client)
    attempt = session.scalar(select(Attempt))
    attempt.model = "overwrite"
    with pytest.raises(ValueError, match="append-only"):
        session.flush()
    session.rollback()


def test_database_blocks_raw_history_and_approved_rubric_edits(client, session):
    ready_workflow(client)
    for statement in [
        "UPDATE grading_attempts SET model = 'changed'",
        "DELETE FROM grade_decisions",
        "DELETE FROM audit_events",
        "UPDATE rubric_versions SET content_hash = 'changed'",
        "DELETE FROM questions",
        "UPDATE criteria SET max_points = 100",
    ]:
        with pytest.raises(IntegrityError):
            session.execute(text(statement))
        session.rollback()
    event = session.scalar(select(AuditEvent))
    session.delete(event)
    with pytest.raises(ValueError, match="append-only"):
        session.flush()
    session.rollback()


def test_run_failure_is_durable(client, session, monkeypatch):
    approve(client)
    identifier = upload(client).json()["id"]

    original = workflow.grade_submission

    def fail(*args):
        raise RuntimeError("Controlled test failure")

    monkeypatch.setattr(workflow, "grade_submission", fail)
    response = run(client, identifier)
    assert response.status_code == 500
    replay = run(client, identifier).json()
    assert replay["status"] == "FAILED"
    assert replay["error_code"] == "OFFLINE_GRADING_ERROR"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0
    assert client.get(f"/api/v1/submissions/{identifier}/grades").json()["status"] == "FAILED"
    monkeypatch.setattr(workflow, "grade_submission", original)
    retried = run(client, identifier, idempotency_key="retry-failed-run")
    assert retried.status_code == 202, retried.text
    assert retried.json()["status"] == "COMPLETED"
    assert retried.json()["id"] != replay["id"]
    assert client.get(f"/api/v1/runs/{replay['id']}").json()["status"] == "FAILED"


def test_validated_proposal_can_be_reviewed_without_replacing_original(client, session):
    identifier, _, grades = ready_workflow(client)
    manual = client.post(
        f"/api/v1/submissions/{identifier}/questions/Q1/reviews",
        json={
            "expected_revision": grades["revision"],
            "reason": "Instructor spotted a mismatch",
        },
    )
    assert manual.status_code == 200, manual.text
    opened = manual.json()
    assert opened["questions"][0]["review"] is not None
    flagged = opened["questions"][2]["review"]
    resolved = client.post(
        f"/api/v1/reviews/{flagged['id']}/resolve",
        json={
            "expected_revision": flagged["revision"],
            "reason": "Checked interpretation",
            "criteria": [{"id": "concept", "points": "3"}, {"id": "interpretation", "points": "1"}],
        },
    ).json()
    assert resolved["status"] == "REVIEW_REQUIRED"  # Manual Q1 review still blocks release.
    review = resolved["questions"][0]["review"]
    corrected = client.post(
        f"/api/v1/reviews/{review['id']}/resolve",
        json={
            "expected_revision": review["revision"],
            "reason": "Instructor corrected the choice mark",
            "criteria": [{"id": "choice", "points": "0"}],
        },
    ).json()
    assert corrected["status"] == "READY_FOR_APPROVAL"
    assert corrected["total"] == "7.00"
    old = session.scalar(
        select(Attempt)
        .join(Question, Question.id == Attempt.question_id)
        .where(Question.external_id == "Q1")
    )
    assert old.result["criteria"][0]["points"] == "2.00"
    assert (
        client.post(
            f"/api/v1/submissions/{identifier}/approve",
            json={
                "expected_revision": grades["revision"],
            },
        ).status_code
        == 409
    )


@pytest.mark.parametrize("value", ["=cmd", "+cmd", "-cmd", "@cmd", "  =cmd", "\tcmd"])
def test_csv_formula_injection_is_escaped(value):
    assert workflow.safe_cell(value).startswith("'")


def test_assignment_csv_contains_only_saved_approved_marks_and_escapes_names(client, session):
    import csv
    import io

    from backend.app.models import ProviderCall

    identifier, _, grades = ready_workflow(client)
    path = f"/api/v1/assignments/{ASSIGNMENT_ID}/approved-grades.csv"
    assert list(csv.reader(io.StringIO(client.get(path).text))) == [["Paper name", "Marks"]]
    review = grades["questions"][2]["review"]
    resolved = client.post(
        f"/api/v1/reviews/{review['id']}/resolve",
        json={
            "expected_revision": review["revision"],
            "reason": "Instructor checked the source",
            "criteria": [{"id": "concept", "points": "3"}, {"id": "interpretation", "points": "1"}],
        },
    ).json()
    # A complete but not approved result must still be excluded.
    assert list(csv.reader(io.StringIO(client.get(path).text))) == [["Paper name", "Marks"]]
    assert (
        client.post(
            f"/api/v1/submissions/{identifier}/approve",
            json={"expected_revision": resolved["revision"] - 1},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/submissions/{identifier}/approve",
            json={"expected_revision": resolved["revision"]},
        ).status_code
        == 200
    )
    second = upload(client, idempotency_key="second-paper", pseudonym="=SUM(1,2).pdf").json()
    second_id = second["id"]
    run(client, second_id, idempotency_key="second-run")
    second_grades = client.get(f"/api/v1/submissions/{second_id}/grades").json()
    second_review = second_grades["questions"][2]["review"]
    second_resolved = client.post(
        f"/api/v1/reviews/{second_review['id']}/resolve",
        json={
            "expected_revision": second_review["revision"],
            "reason": "Instructor checked second paper",
            "criteria": [
                {"id": "concept", "points": "3"},
                {"id": "interpretation", "points": "0.5"},
            ],
        },
    ).json()
    assert (
        client.post(
            f"/api/v1/submissions/{second_id}/approve",
            json={"expected_revision": second_resolved["revision"]},
        ).status_code
        == 200
    )
    before_calls = session.scalar(select(func.count()).select_from(ProviderCall))
    before_decisions = session.scalar(select(func.count()).select_from(Decision))
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["cache-control"] == "private, no-store"
    assert list(csv.reader(io.StringIO(response.text))) == [
        ["Paper name", "Marks"],
        ["demo-001", "9.00"],
        ["'=SUM(1,2).pdf", "8.50"],
    ]
    assert client.get(path).text == response.text
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == before_calls
    assert session.scalar(select(func.count()).select_from(Decision)) == before_decisions
    # Download does not mark anything exported or change the existing run-export workflow.
    assert client.get(f"/api/v1/submissions/{identifier}/grades").json()["status"] == "APPROVED"
    assert client.get(f"/api/v1/assignments/{uuid4()}/approved-grades.csv").status_code == 404
    # Archived papers remain excluded even if their historical state is approved.
    from backend.app.models import DocumentUpload, File, PaperArchive

    settings = get_settings()
    source = File(
        tenant_id=settings.dev_tenant_id,
        course_id=COURSE_ID,
        storage_key="synthetic-archive-source",
        mime="application/pdf",
        sha256="0" * 64,
        size_bytes=1,
    )
    session.add(source)
    session.flush()
    document = DocumentUpload(
        tenant_id=settings.dev_tenant_id,
        assignment_id=ASSIGNMENT_ID,
        rubric_version_id=RUBRIC_ID,
        file_id=source.id,
        idempotency_key="archived-csv-document",
        request_hash="0" * 64,
        extraction={},
    )
    session.add(document)
    session.flush()
    session.add(
        PaperArchive(
            tenant_id=settings.dev_tenant_id,
            assignment_id=ASSIGNMENT_ID,
            submission_id=UUID(second_id),
            document_id=document.id,
            archived_by=settings.dev_user_id,
            manifest_sha256="0" * 64,
        )
    )
    session.commit()
    assert list(csv.reader(io.StringIO(client.get(path).text))) == [
        ["Paper name", "Marks"],
        ["demo-001", "9.00"],
    ]
    settings = get_settings()
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), settings.dev_user_id)
    try:
        assert client.get(path).status_code == 404
    finally:
        app.dependency_overrides.pop(get_actor, None)
