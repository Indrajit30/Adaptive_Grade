"""Management and plain-text intake boundaries for the focused workspace UI."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.main import app
from backend.app.models import Assignment, Course, File, Membership, ProviderCall
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID
from backend.app.services import automatic_exams
from backend.tests.test_guided_setup import text_upload
from backend.tests.test_rubric_imports import SCHEME, new_assignment
from backend.tests.test_rubric_imports import import_client as import_client
from backend.tests.test_workflow import approve, ready_workflow


def test_categories_rename_revisions_and_confirmed_removal(import_client, session):
    client = import_client
    created = client.post(
        "/api/v1/assignments",
        json={
            "course_id": str(COURSE_ID),
            "title": "Midterm",
            "kind": "exam",
            "max_points": "100",
        },
    ).json()
    path = f"/api/v1/assignments/{created['id']}"
    assert created["kind"] == "exam"
    renamed = client.patch(
        path, json={"title": "Midterm 1", "expected_revision": created["revision"]}
    )
    assert renamed.status_code == 200, renamed.text
    current = renamed.json()
    assert current["revision"] > created["revision"]
    assert client.patch(path, json={"title": "Old", "expected_revision": 1}).status_code == 409
    assert (
        client.request(
            "DELETE", path, json={"expected_revision": current["revision"], "confirmed": False}
        ).status_code
        == 422
    )
    assert client.get(path).status_code == 200
    removed = client.request(
        "DELETE", path, json={"expected_revision": current["revision"], "confirmed": True}
    )
    assert removed.status_code == 200, removed.text
    assert client.get(path).status_code == 404
    assert created["id"] not in [
        a["id"]
        for a in client.get(
            f"/api/v1/assignments?course_id={COURSE_ID}&include_archived=true"
        ).json()
    ]
    assert session.get(Assignment, UUID(created["id"])).deleted_at is not None


def test_course_deletion_hides_children_but_retains_grade_and_cost_history(import_client, session):
    client = import_client
    paper, _, _ = ready_workflow(client)
    before = session.scalar(select(func.count()).select_from(ProviderCall))
    path = f"/api/v1/courses/{COURSE_ID}"
    revision = client.get(path).json()["revision"]
    renamed = client.patch(
        path, json={"title": "My statistics", "expected_revision": revision}
    ).json()
    assert renamed["title"] == "My statistics"
    removed = client.request(
        "DELETE", path, json={"expected_revision": renamed["revision"], "confirmed": True}
    )
    assert removed.status_code == 200, removed.text
    assert client.get(path).status_code == 404
    assert client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}").status_code == 404
    assert client.get(f"/api/v1/submissions/{paper}/grades").status_code == 404
    assert not client.get("/api/v1/courses").json()
    assert session.get(Course, COURSE_ID).deleted_at is not None
    assert session.get(Assignment, ASSIGNMENT_ID) is not None
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == before


def test_management_requires_instructor_and_hides_other_tenants(import_client, session):
    settings = get_settings()
    course = session.get(Course, COURSE_ID)
    owner_id = uuid4()
    # Use a real seeded user as member; owner identity is changed only after creating it.
    from backend.app.models import User

    owner = User(
        id=owner_id,
        tenant_id=settings.dev_tenant_id,
        display_name="Owner",
    )
    session.add(owner)
    session.flush()
    course.owner_id = owner_id
    session.add(
        Membership(
            tenant_id=settings.dev_tenant_id,
            course_id=COURSE_ID,
            user_id=settings.dev_user_id,
            role="grader",
        )
    )
    session.commit()
    assert (
        import_client.patch(
            f"/api/v1/courses/{COURSE_ID}",
            json={"title": "No", "expected_revision": course.revision},
        ).status_code
        == 403
    )
    assert (
        import_client.patch(
            f"/api/v1/assignments/{ASSIGNMENT_ID}", json={"title": "No", "expected_revision": 1}
        ).status_code
        == 403
    )
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), settings.dev_user_id)
    assert (
        import_client.patch(
            f"/api/v1/courses/{COURSE_ID}", json={"title": "No", "expected_revision": 1}
        ).status_code
        == 404
    )


def test_total_is_explicit_and_immutable_after_rubric_saved(import_client):
    client = import_client
    assignment = new_assignment(client, maximum="10")
    path = f"/api/v1/assignments/{assignment}"
    updated = client.patch(path, json={"max_points": "5", "expected_revision": 1})
    assert updated.status_code == 200, updated.text
    source = text_upload(client, assignment, SCHEME.encode()).json()
    bad = client.post(
        path + "/use-uploaded-rubric", json={"import_id": source["id"], "expected_max_points": "5"}
    )
    assert bad.status_code == 422 and "rubric totals 4" in bad.text
    updated = client.patch(
        path, json={"max_points": "4", "expected_revision": updated.json()["revision"]}
    )
    used = client.post(
        path + "/use-uploaded-rubric", json={"import_id": source["id"], "expected_max_points": "4"}
    )
    assert used.status_code == 200, used.text
    revision = client.get(path).json()["revision"]
    assert (
        client.patch(path, json={"max_points": "5", "expected_revision": revision}).status_code
        == 409
    )


def test_pasted_answers_are_local_text_with_preview_and_no_recognition(import_client, session):
    client = import_client
    assignment = new_assignment(client)
    source = text_upload(client, assignment, SCHEME.encode()).json()
    client.post(
        f"/api/v1/assignments/{assignment}/use-uploaded-rubric", json={"import_id": source["id"]}
    )
    raw = b"The student explains the method and result."
    response = client.post(
        f"/api/v1/assignments/{assignment}/documents",
        content=raw,
        headers={"Content-Type": "text/plain", "Idempotency-Key": "paste"},
    )
    assert response.status_code == 201, response.text
    doc = response.json()
    assert doc["extraction"]["source_mime"] == "text/plain"
    assert doc["suggested_answers"][0]["status"] == "answered"
    from types import SimpleNamespace

    assert (
        automatic_exams.automatic_strategy(
            SimpleNamespace(extraction=doc["extraction"]),
            SimpleNamespace(content={"questions": [{"id": "Q1"}]}),
        )
        == "text_only"
    )
    assert client.get(f"/api/v1/documents/{doc['id']}/source").content == raw
    preview = client.get(f"/api/v1/documents/{doc['id']}/pages/1/preview")
    assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0


@pytest.mark.parametrize("raw", [b"\x00broken", b"\xff\xfeinvalid", b"   ", b"%PDF-not-text"])
def test_invalid_paste_leaves_no_document_or_file(import_client, session, raw):
    approve(import_client)
    response = import_client.post(
        f"/api/v1/assignments/{ASSIGNMENT_ID}/documents",
        content=raw,
        headers={"Content-Type": "text/plain", "Idempotency-Key": "paste"},
    )
    assert response.status_code in {415, 422}
    assert session.scalar(select(func.count()).select_from(File)) == 0


def test_active_grading_prevents_deletion(import_client, session):
    from backend.app.models import Run

    _, job, _ = ready_workflow(import_client)
    row = session.get(Run, UUID(job["id"]))
    row.status = "GRADING"
    session.commit()
    path = f"/api/v1/courses/{COURSE_ID}"
    revision = import_client.get(path).json()["revision"]
    result = import_client.request(
        "DELETE", path, json={"expected_revision": revision, "confirmed": True}
    )
    assert result.status_code == 409 and "finish" in result.text
    assert session.get(Course, COURSE_ID).deleted_at is None


def test_multiple_pasted_answers_require_valid_question_headings(import_client):
    approve(import_client)
    path = f"/api/v1/assignments/{ASSIGNMENT_ID}/documents"
    headers = {"Content-Type": "text/plain", "Idempotency-Key": "multi"}
    bad = import_client.post(
        path, content=b"Unlabelled answers for many questions", headers=headers
    )
    assert bad.status_code == 422 and "question numbers" in bad.text
    good = import_client.post(path, content=b"Q1\nA\nQ2\n42\nQ3\nExplanation.", headers=headers)
    assert good.status_code == 201, good.text
    assert [a["status"] for a in good.json()["suggested_answers"]] == ["answered"] * 3
