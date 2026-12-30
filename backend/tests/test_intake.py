from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.main import app
from backend.app.models import (
    DocumentUpload,
    File,
    IntakeAttempt,
    IntakeBatch,
    IntakeJob,
    Membership,
    ProviderCall,
    Submission,
    User,
)
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, RUBRIC_ID
from backend.app.services import intake, workflow
from backend.tests.test_documents import confirmation, make_pdf
from backend.tests.test_documents import pdf_client as pdf_client
from backend.tests.test_workflow import approve


def create(client, contents, **overrides):
    payload = {
        "rubric_version_id": str(RUBRIC_ID),
        "idempotency_key": "batch-1",
        "files": [
            {
                "client_key": str(uuid4()),
                "display_name": f"paper-{i}.pdf",
                "pseudonym": f"student-{i}",
                "size_bytes": len(content),
            }
            for i, content in enumerate(contents)
        ],
    }
    payload.update(overrides)
    return client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/intake-batches", json=payload), payload


def upload(client, job, raw, mime="application/pdf"):
    return client.post(
        f"/api/v1/intake-jobs/{job['id']}/file", content=raw, headers={"Content-Type": mime}
    )


def get_batch(client, identifier):
    response = client.get(f"/api/v1/intake-batches/{identifier}")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


def act(client, job, action, **overrides):
    payload = {
        "expected_revision": job["revision"],
        "action": action,
        "idempotency_key": str(uuid4()),
    }
    payload.update(overrides)
    return client.post(f"/api/v1/intake-jobs/{job['id']}/actions", json=payload), payload


def process(session):
    session.rollback()
    result = intake.process_one(session.get_bind(), workflow.get_settings())
    session.expire_all()
    return result


def test_batch_independent_failures_pin_sources_and_require_human_mapping(pdf_client, session):
    approve(pdf_client)
    raws = [make_pdf(), b"%PDF-1.7\nbroken", make_pdf(image_only=True)]
    response, payload = create(pdf_client, raws)
    assert response.status_code == 201, response.text
    batch = response.json()
    by_key = {job["client_key"]: job for job in batch["jobs"]}
    for spec, raw in zip(payload["files"], raws, strict=True):
        result = upload(pdf_client, by_key[spec["client_key"]], raw)
        assert result.status_code == 202, result.text
    assert process(session) and process(session) and process(session)
    assert not process(session)
    batch = get_batch(pdf_client, batch["id"])
    assert batch["status"] == "ATTENTION_REQUIRED"
    assert sorted(job["status"] for job in batch["jobs"]) == ["FAILED", "SUCCEEDED", "SUCCEEDED"]
    assert batch["extraction_finished"] == 3
    assert session.scalar(select(func.count()).select_from(Submission)) == 0
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0
    for job in batch["jobs"]:
        assert job["attempt_count"] == 1
        if job["status"] == "SUCCEEDED":
            assert job["stage"] == "REVIEW_REQUIRED"
            document = pdf_client.get(f"/api/v1/documents/{job['document_id']}").json()
            assert document["rubric_version_id"] == str(RUBRIC_ID)
            assert pdf_client.get(f"/api/v1/documents/{job['document_id']}/source").content in raws
            if job["display_name"] == "paper-0.pdf":
                data = confirmation(document)
                saved = pdf_client.post(f"/api/v1/documents/{document['id']}/confirm", json=data)
                assert saved.status_code == 201, saved.text
    after = get_batch(pdf_client, batch["id"])
    confirmed = next(job for job in after["jobs"] if job["display_name"] == "paper-0.pdf")
    assert confirmed["stage"] == "READY_FOR_GRADING" and confirmed["submission_id"]
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0


def test_manifest_upload_and_action_replay(pdf_client, session):
    approve(pdf_client)
    raw = make_pdf()
    response, payload = create(pdf_client, [raw])
    batch = response.json()
    path = f"/api/v1/assignments/{ASSIGNMENT_ID}/intake-batches"
    assert pdf_client.post(path, json=payload).json()["id"] == batch["id"]
    payload["files"][0]["pseudonym"] = "changed"
    assert pdf_client.post(path, json=payload).status_code == 409
    job = batch["jobs"][0]
    first = upload(pdf_client, job, raw)
    assert first.status_code == 202, first.text
    assert upload(pdf_client, job, raw).json()["revision"] == first.json()["revision"]
    assert upload(pdf_client, job, make_pdf(["different"])).status_code == 409
    assert session.scalar(select(func.count()).select_from(File)) == 1
    cancelled, action_payload = act(pdf_client, first.json(), "cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert act(pdf_client, first.json(), "retry")[0].status_code == 409
    replay = pdf_client.post(f"/api/v1/intake-jobs/{job['id']}/actions", json=action_payload)
    assert replay.json()["revision"] == cancelled.json()["revision"]
    action_payload["action"] = "retry"
    assert (
        pdf_client.post(f"/api/v1/intake-jobs/{job['id']}/actions", json=action_payload).status_code
        == 409
    )
    retried, _ = act(pdf_client, cancelled.json(), "retry")
    assert retried.json()["status"] == "QUEUED"
    assert process(session)
    complete = get_batch(pdf_client, batch["id"])["jobs"][0]
    assert act(pdf_client, complete, "retry")[0].status_code == 409
    assert act(pdf_client, complete, "cancel")[0].status_code == 409
    assert upload(pdf_client, job, raw).json()["document_id"] == complete["document_id"]
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 1


@pytest.mark.parametrize("mode", ["mime", "size", "magic", "limit"])
def test_bad_upload_is_recorded_and_can_be_reselected(pdf_client, session, monkeypatch, mode):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    job = batch["jobs"][0]
    if mode == "limit":
        current = workflow.get_settings().model_copy(update={"max_upload_bytes": 10})
        monkeypatch.setattr(workflow, "get_settings", lambda: current)
    bad = b"a" * len(raw) if mode == "magic" else raw + b" " if mode == "size" else raw
    result = upload(pdf_client, job, bad, "text/plain" if mode == "mime" else "application/pdf")
    assert result.status_code in {413, 415, 422}, result.text
    failed = get_batch(pdf_client, batch["id"])["jobs"][0]
    assert failed["status"] == "FAILED" and failed["attempt_count"] == 0
    assert failed["error_code"]
    assert session.scalar(select(func.count()).select_from(File)) == 0
    retry, _ = act(pdf_client, failed, "retry")
    assert retry.json()["status"] == "AWAITING_UPLOAD"


def test_stale_worker_cannot_finalize_after_restart_or_cancel(pdf_client, session):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    job = upload(pdf_client, batch["jobs"][0], raw).json()
    engine, settings = session.get_bind(), workflow.get_settings()
    session.rollback()
    now = datetime.now(UTC)
    old = intake.claim(engine, settings, now=now)
    assert old and intake.claim(engine, settings, now=now) is None
    new = intake.claim(
        engine, settings, now=now + timedelta(seconds=settings.intake_lease_seconds + 1)
    )
    assert new and old[1] != new[1]
    assert not intake.work(engine, settings, *old)
    session.expire_all()
    current = pdf_client.get(f"/api/v1/intake-jobs/{job['id']}").json()
    assert [a["status"] for a in current["attempts"]] == ["PROCESSING", "INTERRUPTED"]
    assert act(pdf_client, current, "cancel")[0].status_code == 200
    assert not intake.work(engine, settings, *new)
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 0
    current = pdf_client.get(f"/api/v1/intake-jobs/{job['id']}").json()
    assert [a["status"] for a in current["attempts"]] == ["CANCELLED", "INTERRUPTED"]
    assert act(pdf_client, current, "retry")[0].status_code == 200
    assert process(session)
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 1


def test_cancel_during_parser_fences_result(pdf_client, session, monkeypatch):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    job = upload(pdf_client, batch["jobs"][0], raw).json()
    engine, settings = session.get_bind(), workflow.get_settings()
    session.rollback()
    claimed = intake.claim(engine, settings)
    original = intake.run_pdf_worker

    def cancel(content, config):
        with Session(engine) as other:
            row = other.get(IntakeJob, UUID(job["id"]))
            from backend.app.domain.intake import IntakeActionCreate

            intake.action(
                other,
                Actor(row.tenant_id, row.requested_by),
                row.id,
                IntakeActionCreate(
                    expected_revision=row.revision,
                    idempotency_key="cancel-during-parse",
                    action="cancel",
                ),
            )
        return original(content, config)

    monkeypatch.setattr(intake, "run_pdf_worker", cancel)
    assert not intake.work(engine, settings, *claimed)
    session.expire_all()
    assert get_batch(pdf_client, batch["id"])["jobs"][0]["status"] == "CANCELLED"
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 0


def test_recovery_limit_does_not_block_other_papers(pdf_client, session):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw, raw])[0].json()
    # Queue just one, exhaust its lease, then enqueue the second.
    upload(pdf_client, batch["jobs"][0], raw)
    engine = session.get_bind()
    settings = workflow.get_settings().model_copy(update={"intake_max_recoveries": 1})
    session.rollback()
    now = datetime.now(UTC)
    assert intake.claim(engine, settings, now=now)
    later = now + timedelta(seconds=settings.intake_lease_seconds + 1)
    assert intake.claim(engine, settings, now=later)
    upload(pdf_client, batch["jobs"][1], raw)
    session.rollback()
    claimed = intake.claim(
        engine, settings, now=later + timedelta(seconds=settings.intake_lease_seconds + 1)
    )
    assert claimed and str(claimed[0]) == batch["jobs"][1]["id"]
    assert intake.work(engine, settings, *claimed)
    session.expire_all()
    jobs = get_batch(pdf_client, batch["id"])["jobs"]
    assert {job["status"] for job in jobs} == {"FAILED", "SUCCEEDED"}
    assert next(job for job in jobs if job["status"] == "FAILED")["error_code"] == "RECOVERY_LIMIT"


def test_tenant_course_and_write_boundaries(pdf_client, session):
    approve(pdf_client)
    batch = create(pdf_client, [make_pdf()])[0].json()
    job = batch["jobs"][0]
    user = User(tenant_id=get_settings().dev_tenant_id, display_name="Viewer")
    session.add(user)
    session.flush()
    membership = Membership(
        tenant_id=user.tenant_id, course_id=COURSE_ID, user_id=user.id, role="viewer"
    )
    session.add(membership)
    session.commit()
    app.dependency_overrides[get_actor] = lambda: Actor(user.tenant_id, user.id)
    assert get_batch(pdf_client, batch["id"])["id"] == batch["id"]
    assert upload(pdf_client, job, make_pdf()).status_code == 404
    assert act(pdf_client, job, "cancel")[0].status_code == 404
    assert create(pdf_client, [make_pdf()], idempotency_key="viewer")[0].status_code == 404
    session.delete(membership)
    session.commit()
    assert pdf_client.get(f"/api/v1/intake-batches/{batch['id']}").status_code == 404
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), user.id)
    assert pdf_client.get(f"/api/v1/intake-jobs/{job['id']}").status_code == 404


def test_queued_source_is_reauthorized_before_extraction(pdf_client, session, monkeypatch):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    upload(pdf_client, batch["jobs"][0], raw)
    with monkeypatch.context() as patch:
        patch.setattr(
            intake,
            "batch_access",
            lambda *a, **k: (_ for _ in ()).throw(workflow.WorkflowError(404, "Unavailable")),
        )
        patch.setattr(
            intake, "run_pdf_worker", lambda *a: pytest.fail("Must reauthorize before parsing")
        )
        assert process(session)
    assert get_batch(pdf_client, batch["id"])["jobs"][0]["status"] == "FAILED"


def test_batch_manifest_validation_and_bounds(pdf_client, monkeypatch):
    assert create(pdf_client, [b"abc"])[0].status_code == 409  # No approved rubric.
    approve(pdf_client)
    _, payload = create(pdf_client, [b"abc"])
    path = f"/api/v1/assignments/{ASSIGNMENT_ID}/intake-batches"
    payload["idempotency_key"] = "invalid"
    payload["files"] *= 2
    assert pdf_client.post(path, json=payload).status_code == 422
    payload["files"] = payload["files"][:1]
    payload["files"][0]["display_name"] = "../../private.pdf"
    assert pdf_client.post(path, json=payload).status_code == 422
    payload["files"][0]["display_name"] = "paper.pdf"
    small = workflow.get_settings().model_copy(update={"intake_max_batch_bytes": 2})
    monkeypatch.setattr(workflow, "get_settings", lambda: small)
    assert pdf_client.post(path, json=payload).status_code == 413


def test_completed_history_is_immutable_in_orm_and_sql(pdf_client, session):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    job = batch["jobs"][0]
    upload(pdf_client, job, raw)
    assert process(session)
    row = session.get(IntakeJob, UUID(job["id"]))
    row.status = "FAILED"
    with pytest.raises(ValueError, match="immutable"):
        session.commit()
    session.rollback()
    for statement in [
        "UPDATE intake_jobs SET status='FAILED', document_id=NULL",
        "UPDATE intake_jobs SET content_sha256='tampered'",
        "UPDATE intake_batches SET request_hash='tampered'",
        "UPDATE intake_attempts SET error_code='tampered'",
        "DELETE FROM intake_jobs",
        "DELETE FROM intake_attempts",
        "DELETE FROM intake_batches",
    ]:
        with pytest.raises(IntegrityError):
            session.execute(text(statement))
            session.commit()
        session.rollback()
    assert session.scalar(select(func.count()).select_from(IntakeBatch)) == 1
    assert session.scalar(select(func.count()).select_from(IntakeAttempt)) == 1


def test_rubric_stays_pinned_when_another_version_is_approved(pdf_client, session, rubric_data):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    upload(pdf_client, batch["jobs"][0], raw)
    response = pdf_client.post(f"/api/v1/assignments/{ASSIGNMENT_ID}/rubrics", json=rubric_data)
    assert response.status_code == 201, response.text
    rubric = response.json()
    assert (
        pdf_client.post(
            f"/api/v1/rubrics/{rubric['id']}/approve",
            json={"expected_revision": rubric["revision"]},
        ).status_code
        == 200
    )
    assert process(session)
    completed = get_batch(pdf_client, batch["id"])
    document = pdf_client.get(f"/api/v1/documents/{completed['jobs'][0]['document_id']}").json()
    assert document["rubric_version_id"] == str(RUBRIC_ID)
    assert completed["rubric_version_id"] == str(RUBRIC_ID)


def test_source_is_frozen_after_acceptance_before_processing(pdf_client, session):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    upload(pdf_client, batch["jobs"][0], raw)
    with pytest.raises(IntegrityError):
        session.execute(text("UPDATE intake_jobs SET content_sha256='tampered'"))
        session.commit()
    session.rollback()
    job = session.get(IntakeJob, UUID(batch["jobs"][0]["id"]))
    job.content_sha256 = "tampered"
    with pytest.raises(ValueError, match="immutable"):
        session.commit()
    session.rollback()
    assert process(session)


def test_authorization_is_checked_again_after_parser_finishes(pdf_client, session, monkeypatch):
    from backend.app.models import Assignment

    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    upload(pdf_client, batch["jobs"][0], raw)
    engine = session.get_bind()
    original = intake.run_pdf_worker

    def archive(content, settings):
        result = original(content, settings)
        with Session(engine) as other:
            other.get(Assignment, ASSIGNMENT_ID).status = "ARCHIVED"
            other.commit()
        return result

    monkeypatch.setattr(intake, "run_pdf_worker", archive)
    assert process(session)
    job = get_batch(pdf_client, batch["id"])["jobs"][0]
    assert job["status"] == "FAILED" and job["error_code"] == "ACCESS_UNAVAILABLE"
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 0


def test_external_upload_cannot_occupy_a_job_document_key(pdf_client, session):
    approve(pdf_client)
    raw = make_pdf()
    batch = create(pdf_client, [raw])[0].json()
    job = batch["jobs"][0]
    response = pdf_client.post(
        f"/api/v1/assignments/{ASSIGNMENT_ID}/documents",
        content=raw,
        headers={"Content-Type": "application/pdf", "Idempotency-Key": "intake:" + job["id"]},
    )
    assert response.status_code == 422
    assert session.scalar(select(func.count()).select_from(DocumentUpload)) == 0
    upload(pdf_client, job, raw)
    assert process(session)
