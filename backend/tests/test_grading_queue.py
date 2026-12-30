from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.domain.grading_queue import GradingActionCreate
from backend.app.main import app
from backend.app.models import (
    Assignment,
    Attempt,
    Decision,
    File,
    GradingAction,
    GradingJob,
    GradingJobAttempt,
    Membership,
    ProviderCall,
    Submission,
    User,
)
from backend.app.providers.openai_grader import OpenAIGrader
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, RUBRIC_ID
from backend.app.services import grading_queue as queue
from backend.app.services import workflow
from backend.tests.test_workflow import approve, upload
from backend.tests.test_workflow import client as client


def enqueue(client, count=2, *, approve_first=True, **overrides):
    if approve_first:
        approve(client)
    ids = []
    for i in range(count):
        response = upload(client, pseudonym=f"queued-{i}", idempotency_key=f"upload-{i}")
        assert response.status_code == 201, response.text
        ids.append(response.json()["id"])
    payload = {
        "rubric_version_id": str(RUBRIC_ID),
        "submission_ids": ids,
        "idempotency_key": "queued-run",
        "execution_mode": "background",
    }
    payload.update(overrides)
    response = client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/runs", json=payload)
    return response, payload


def view(client, identifier):
    response = client.get(f"/api/v1/runs/{identifier}")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


def process(session):
    session.rollback()
    result = queue.process_one(session.get_bind(), workflow.get_settings())
    session.expire_all()
    return result


def action(client, job, name, **overrides):
    data = {"action": name, "expected_revision": job["revision"], "idempotency_key": str(uuid4())}
    data.update(overrides)
    return client.post(f"/api/v1/grading-jobs/{job['id']}/actions", json=data), data


def test_enqueue_is_durable_offline_and_records_each_paper_independently(
    client, session, monkeypatch
):
    monkeypatch.setattr(OpenAIGrader, "grade", lambda *a: pytest.fail("No model calls are allowed"))
    response, _ = enqueue(client)
    assert response.status_code == 202, response.text
    run = response.json()
    assert run["mode"] == "background_offline" and run["status"] == "QUEUED"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0
    assert all(s.status == "GRADING" for s in session.scalars(select(Submission)))
    assert process(session)
    midway = view(client, run["id"])
    assert midway["finished"] == 1 and midway["counts"] == {"SUCCEEDED": 1, "QUEUED": 1}
    assert process(session) and not process(session)
    result = view(client, run["id"])
    assert result["status"] == "COMPLETED" and result["finished"] == 2
    assert all(j["submission_status"] == "REVIEW_REQUIRED" for j in result["jobs"])
    assert session.scalar(select(func.count()).select_from(Attempt)) == 6
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0
    assert result["actual_cost_usd"] == "0.00"
    assert (
        client.post(
            f"/api/v1/runs/{run['id']}/exports", json={"idempotency_key": "no-export"}
        ).status_code
        == 409
    )
    assert len(client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}/grading-runs").json()) == 1


def test_partial_failure_rolls_back_one_paper_and_retry_skips_success(client, session, monkeypatch):
    response, _ = enqueue(client)
    run = response.json()
    failing = UUID(run["jobs"][0]["submission_id"])
    original = workflow.grade_submission

    def fail_after_score_writes(session, actor, row, paper, rubric, **options):
        result = original(session, actor, row, paper, rubric, **options)
        if paper.id == failing and options.get("prepared") is not None:
            raise RuntimeError("Synthetic persistence failure")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(workflow, "grade_submission", fail_after_score_writes)
        assert process(session) and process(session)
    result = view(client, run["id"])
    assert result["status"] == "PARTIAL"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 3
    assert session.scalar(select(func.count()).select_from(Decision)) == 3
    failed = next(j for j in result["jobs"] if j["status"] == "FAILED")
    successful = next(j for j in result["jobs"] if j["status"] == "SUCCEEDED")
    successful_ids = list(session.scalars(select(Attempt.id)))
    assert action(client, successful, "retry")[0].status_code == 409
    retry, _ = action(client, failed, "retry")
    assert retry.status_code == 200, retry.text
    assert process(session)
    result = view(client, run["id"])
    assert result["status"] == "COMPLETED"
    assert set(successful_ids).issubset(set(session.scalars(select(Attempt.id))))
    assert session.scalar(select(func.count()).select_from(Attempt)) == 6
    retried = client.get(f"/api/v1/grading-jobs/{failed['id']}").json()
    assert [a["status"] for a in retried["attempts"]] == ["SUCCEEDED", "FAILED"]
    assert action(client, result["jobs"][0], "cancel")[0].status_code == 409


def test_run_replay_cancel_retry_and_stale_actions(client, session):
    response, payload = enqueue(client)
    run = response.json()
    path = f"/api/v1/assignments/{ASSIGNMENT_ID}/runs"
    assert client.post(path, json=payload).json()["id"] == run["id"]
    assert session.scalar(select(func.count()).select_from(GradingJob)) == 2
    payload["spend_cap_usd"] = "1"
    assert client.post(path, json=payload).status_code == 409
    cancel = {
        "action": "cancel",
        "expected_revision": run["revision"],
        "idempotency_key": "cancel-run",
    }
    response = client.post(f"/api/v1/runs/{run['id']}/cancel", json=cancel)
    assert response.status_code == 200, response.text
    cancelled = response.json()
    assert cancelled["status"] == "CANCELLED"
    assert all(s.status == "READY" for s in session.scalars(select(Submission)))
    assert (
        client.post(f"/api/v1/runs/{run['id']}/cancel", json=cancel).json()["revision"]
        == cancelled["revision"]
    )
    cancel["idempotency_key"] = "stale"
    assert client.post(f"/api/v1/runs/{run['id']}/cancel", json=cancel).status_code == 409
    job = cancelled["jobs"][0]
    retry, data = action(client, job, "retry")
    assert retry.status_code == 200, retry.text
    assert action(client, job, "retry", **data)[0].json()["revision"] == retry.json()["revision"]
    assert process(session)
    assert view(client, run["id"])["status"] == "PARTIAL"
    assert session.scalar(select(func.count()).select_from(GradingAction)) == 2


def test_expired_lease_fences_old_worker_without_duplicate_scores(client, session):
    run = enqueue(client, count=1)[0].json()
    engine, settings = session.get_bind(), workflow.get_settings()
    session.rollback()
    now = datetime.now(UTC)
    old = queue.claim(engine, settings, now=now)
    assert old and queue.claim(engine, settings, now=now) is None
    newer = queue.claim(
        engine, settings, now=now + timedelta(seconds=settings.grading_lease_seconds + 1)
    )
    assert newer and newer[1] != old[1]
    assert not queue.work(engine, settings, *old)
    assert queue.work(engine, settings, *newer)
    assert not queue.work(engine, settings, *newer)
    session.expire_all()
    assert view(client, run["id"])["status"] == "COMPLETED"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 3
    assert [
        a.status
        for a in session.scalars(select(GradingJobAttempt).order_by(GradingJobAttempt.number))
    ] == ["INTERRUPTED", "SUCCEEDED"]


def test_cancel_while_computing_discards_prepared_results(client, session, monkeypatch):
    run = enqueue(client, count=1)[0].json()
    job_id = UUID(run["jobs"][0]["id"])
    engine, settings = session.get_bind(), workflow.get_settings()
    session.rollback()
    claimed = queue.claim(engine, settings)
    original = workflow.grade_submission

    def cancel(*args, **options):
        result = original(*args, **options)
        if options.get("prepare_only"):
            with Session(engine) as other:
                row = other.get(GradingJob, job_id)
                queue.action(
                    other,
                    Actor(row.tenant_id, row.requested_by),
                    row.id,
                    GradingActionCreate(
                        action="cancel",
                        expected_revision=row.revision,
                        idempotency_key="cancel-during-computation",
                    ),
                )
        return result

    monkeypatch.setattr(workflow, "grade_submission", cancel)
    assert not queue.work(engine, settings, *claimed)
    session.expire_all()
    assert view(client, run["id"])["status"] == "CANCELLED"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0
    assert session.scalar(select(Submission.status)) == "READY"


def test_recovery_limit_requires_explicit_retry(client, session):
    run = enqueue(client, count=1)[0].json()
    settings = workflow.get_settings().model_copy(update={"grading_max_recoveries": 1})
    engine = session.get_bind()
    session.rollback()
    now = datetime.now(UTC)
    assert queue.claim(engine, settings, now=now)
    later = now + timedelta(seconds=settings.grading_lease_seconds + 1)
    assert queue.claim(engine, settings, now=later)
    last = queue.claim(
        engine, settings, now=later + timedelta(seconds=settings.grading_lease_seconds + 1)
    )
    assert queue.work(engine, settings, *last)
    session.expire_all()
    result = view(client, run["id"])
    assert result["status"] == "FAILED" and result["jobs"][0]["error_code"] == "RECOVERY_LIMIT"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0
    assert action(client, result["jobs"][0], "retry")[0].status_code == 200
    assert process(session)


def test_cancelled_paper_resumes_from_its_original_run(client, session):
    run, payload = enqueue(client, count=1)
    job = run.json()["jobs"][0]
    assert action(client, job, "cancel")[0].status_code == 200
    payload["idempotency_key"] = "new-run"
    newer = client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/runs", json=payload)
    assert newer.status_code == 409, newer.text
    old = client.get(f"/api/v1/grading-jobs/{job['id']}").json()
    assert action(client, old, "retry")[0].status_code == 200
    assert process(session)
    assert view(client, run.json()["id"])["status"] == "COMPLETED"
    detail = client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}").json()
    assert detail["submissions"][0]["grading_run_id"] == run.json()["id"]


def test_archiving_during_computation_prevents_publication(client, session, monkeypatch):
    run = enqueue(client, count=1)[0].json()
    engine = session.get_bind()
    original = workflow.grade_submission

    def archive(*args, **options):
        result = original(*args, **options)
        if options.get("prepare_only"):
            with Session(engine) as other:
                other.get(Assignment, ASSIGNMENT_ID).status = "ARCHIVED"
                other.commit()
        return result

    monkeypatch.setattr(workflow, "grade_submission", archive)
    assert process(session)
    result = view(client, run["id"])
    assert (
        result["status"] == "FAILED"
        and result["jobs"][0]["error_code"] == "SOURCE_OR_ACCESS_UNAVAILABLE"
    )
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0


def test_permissions_and_paid_background_rejection(client, session):
    run, payload = enqueue(client, count=1)
    assert run.status_code == 202, run.text
    job = run.json()["jobs"][0]
    payload.update(
        provider="openai", allow_live=True, content_authorized=True, idempotency_key="never-paid"
    )
    assert client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/runs", json=payload).status_code == 422
    user = User(tenant_id=get_settings().dev_tenant_id, display_name="Viewer")
    session.add(user)
    session.flush()
    session.add(
        Membership(tenant_id=user.tenant_id, user_id=user.id, course_id=COURSE_ID, role="viewer")
    )
    session.commit()
    app.dependency_overrides[get_actor] = lambda: Actor(user.tenant_id, user.id)
    assert view(client, run.json()["id"])["mode"] == "background_offline"
    assert action(client, job, "cancel")[0].status_code == 404
    payload.update(provider="fake", allow_live=False, content_authorized=False)
    assert client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/runs", json=payload).status_code == 404
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), user.id)
    assert client.get(f"/api/v1/grading-jobs/{job['id']}").status_code == 404
    assert client.get(f"/api/v1/runs/{run.json()['id']}").status_code == 404


def test_completed_jobs_attempts_and_inputs_are_immutable(client, session):
    run = enqueue(client, count=1)[0].json()
    assert process(session)
    job = session.get(GradingJob, UUID(run["jobs"][0]["id"]))
    job.status = "FAILED"
    with pytest.raises(ValueError, match="immutable"):
        session.commit()
    session.rollback()
    for statement in [
        "UPDATE grading_jobs SET status='QUEUED'",
        "UPDATE grading_jobs SET source_fingerprint='x'",
        "UPDATE grading_job_attempts SET error_code='x'",
        "DELETE FROM grading_jobs",
        "DELETE FROM grading_job_attempts",
        "UPDATE grading_runs SET provider='openai'",
        "UPDATE grading_runs SET request_hash='x'",
    ]:
        with pytest.raises(IntegrityError):
            session.execute(text(statement))
            session.commit()
        session.rollback()
    assert session.scalar(select(func.count()).select_from(Attempt)) == 3


def test_tampered_inputs_are_rejected_before_work(client, session):
    run = enqueue(client, count=1)[0].json()
    file = session.scalar(select(File))
    file.sha256 = "a" * 64
    session.commit()
    assert process(session)
    assert view(client, run["id"])["status"] == "FAILED"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0


def test_background_results_still_require_every_papers_approval_before_export(client, session):
    run = enqueue(client)[0].json()
    assert process(session) and process(session)
    export_path = f"/api/v1/runs/{run['id']}/exports"
    for index, job in enumerate(run["jobs"]):
        identifier = job["submission_id"]
        grades = client.get(f"/api/v1/submissions/{identifier}/grades").json()
        review = grades["questions"][2]["review"]
        resolved = client.post(
            f"/api/v1/reviews/{review['id']}/resolve",
            json={
                "expected_revision": review["revision"],
                "reason": "Synthetic instructor adjudication",
                "criteria": [
                    {"id": "concept", "points": "3"},
                    {"id": "interpretation", "points": "1"},
                ],
            },
        )
        assert resolved.status_code == 200, resolved.text
        approved = client.post(
            f"/api/v1/submissions/{identifier}/approve",
            json={"expected_revision": resolved.json()["revision"]},
        )
        assert approved.status_code == 200, approved.text
        response = client.post(export_path, json={"idempotency_key": "approved-only-export"})
        if index == 0:
            assert response.status_code == 409
        else:
            assert response.status_code == 200, response.text
            assert response.text.count(",9.00,10.00,APPROVED") == 2
    assert all(j["submission_status"] == "EXPORTED" for j in view(client, run["id"])["jobs"])
    assert session.scalar(select(func.count()).select_from(Attempt)) == 6


def test_original_bytes_are_checked_for_queued_typed_answers(client, session):
    run = enqueue(client, count=1)[0].json()
    file = session.scalar(select(File))
    path = workflow.get_settings().storage_root / file.storage_key
    path.write_bytes(b"changed synthetic source")
    assert process(session)
    assert view(client, run["id"])["jobs"][0]["status"] == "FAILED"
    assert session.scalar(select(func.count()).select_from(Attempt)) == 0


def test_confirmed_pdf_uses_the_same_source_and_review_gates_in_background(client, session):
    from backend.tests.test_documents import confirmation, upload_pdf

    approve(client)
    document = upload_pdf(client).json()
    confirmed = client.post(
        f"/api/v1/documents/{document['id']}/confirm", json=confirmation(document)
    )
    assert confirmed.status_code == 201, confirmed.text
    response = client.post(
        f"/api/v1/assignments/{ASSIGNMENT_ID}/runs",
        json={
            "execution_mode": "background",
            "rubric_version_id": str(RUBRIC_ID),
            "submission_ids": [confirmed.json()["id"]],
            "idempotency_key": "queued-pdf",
        },
    )
    assert response.status_code == 202, response.text
    assert process(session)
    grades = client.get(f"/api/v1/submissions/{confirmed.json()['id']}/grades").json()
    assert grades["status"] == "REVIEW_REQUIRED"
    assert grades["questions"][1]["source"]["document_id"] == document["id"]
    assert grades["questions"][1]["criteria"][0]["evidence"][0]["sha256"] == document["sha256"]


def test_background_validation_and_reservation_prevent_overlapping_runs(client, session):
    approve(client)
    paper = upload(client).json()
    path = f"/api/v1/assignments/{ASSIGNMENT_ID}/runs"
    payload = {
        "execution_mode": "background",
        "rubric_version_id": str(RUBRIC_ID),
        "submission_ids": [paper["id"]],
        "idempotency_key": "validations",
    }
    assert (
        client.post(
            path, json={**payload, "submission_ids": [paper["id"], paper["id"]]}
        ).status_code
        == 422
    )
    assert client.post(path, json={**payload, "spend_cap_usd": "6"}).status_code == 422
    response = client.post(path, json=payload)
    assert response.status_code == 202, response.text
    assert client.post(path, json={**payload, "idempotency_key": "overlap"}).status_code == 409
    assert (
        client.post(
            path,
            json={**payload, "execution_mode": "synchronous", "idempotency_key": "sync-overlap"},
        ).status_code
        == 409
    )
    assert session.scalar(select(func.count()).select_from(GradingJob)) == 1
