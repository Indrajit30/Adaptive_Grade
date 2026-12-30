"""Course ownership and professor text-rubric source/approval gates."""

import copy
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.main import app
from backend.app.models import Assignment, Course, File
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, seed
from backend.tests.test_rubric_imports import import_client as import_client
from backend.tests.test_rubric_imports import new_assignment
from backend.tests.test_workflow import client as client


def test_add_course_owns_new_course_and_cannot_choose_other_owner(client, session):
    response = client.post("/api/v1/courses", json={"title": "  New Statistics  "})
    assert response.status_code == 201, response.text
    course = response.json()
    assert course["title"] == "New Statistics"
    assert any(c["id"] == course["id"] for c in client.get("/api/v1/courses").json())
    row = session.scalar(select(Course).where(Course.title == "New Statistics"))
    assert row.owner_id == get_settings().dev_user_id
    assert client.post("/api/v1/courses", json={"title": "   "}).status_code == 422
    assert (
        client.post(
            "/api/v1/courses", json={"title": "Hidden", "owner_id": str(uuid4())}
        ).status_code
        == 422
    )
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), get_settings().dev_user_id)
    assert client.get("/api/v1/courses/" + course["id"]).status_code == 404
    assert client.post("/api/v1/courses", json={"title": "Wrong tenant"}).status_code == 404


def text_upload(client, assignment, raw, key="text-key"):
    return client.post(
        f"/api/v1/assignments/{assignment}/rubric-imports",
        content=raw,
        headers={"Content-Type": "text/plain", "Idempotency-Key": key},
    )


def test_archived_setup_assignments_stay_out_of_normal_list_after_seeding(client, session):
    assignment = session.get(Assignment, ASSIGNMENT_ID)
    assignment.status = "ARCHIVED"
    session.commit()
    seed(session)
    path = f"/api/v1/assignments?course_id={COURSE_ID}"
    assert client.get(path).json() == []
    archived = client.get(path + "&include_archived=true").json()
    assert [(a["id"], a["status"]) for a in archived] == [(str(ASSIGNMENT_ID), "ARCHIVED")]
    assert client.get(f"/api/v1/assignments/{ASSIGNMENT_ID}").status_code == 200
    new = new_assignment(client, maximum="100")
    assert [a["id"] for a in client.get(path).json()] == [new]
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), uuid4())
    assert client.get(path + "&include_archived=true").status_code == 404


def test_professor_text_import_source_review_and_human_distribution_confirmation(import_client):
    assignment = new_assignment(import_client)
    raw = b"Q1 (4 marks)\nCorrect method [2 marks]\nCorrect result [2 marks]"
    response = text_upload(import_client, assignment, raw)
    assert response.status_code == 201, response.text
    source = response.json()
    assert source["source_mime"] == "text/plain"
    assert source["proposal"]["rubric"]["max_points"] == "4"
    assert text_upload(import_client, assignment, raw).json()["id"] == source["id"]
    assert text_upload(import_client, assignment, raw + b" changed").status_code == 409
    original = import_client.get(f"/api/v1/rubric-imports/{source['id']}/source")
    assert original.content == raw and original.headers["content-type"].startswith("text/plain")
    assert original.headers["content-disposition"].endswith('.txt"')
    preview = import_client.get(f"/api/v1/rubric-imports/{source['id']}/pages/1/preview")
    assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")
    rubric = copy.deepcopy(source["proposal"]["rubric"])
    rubric["source"] = {
        "document_id": source["id"],
        "sha256": source["sha256"],
        "reviewed": False,
        "references": source["proposal"]["references"],
    }
    saved = import_client.post(f"/api/v1/assignments/{assignment}/rubrics", json=rubric)
    assert saved.status_code == 201, saved.text
    version = saved.json()
    path = f"/api/v1/rubrics/{version['id']}"
    assert (
        import_client.post(
            path + "/approve", json={"expected_revision": version["revision"]}
        ).status_code
        == 422
    )
    rubric["source"]["reviewed"] = True
    rubric["unresolved_flags"] = []
    updated = import_client.patch(
        path, json={"expected_revision": version["revision"], "rubric": rubric}
    )
    assert updated.status_code == 200, updated.text
    assert (
        import_client.post(
            path + "/approve", json={"expected_revision": updated.json()["revision"]}
        ).status_code
        == 200
    )


@pytest.mark.parametrize("content", [b"\x00binary", b"\xff\xfeinvalid", b"%PDF-not-text", b"   "])
def test_invalid_text_rubric_leaves_no_source_file(import_client, session, content):
    assignment = new_assignment(import_client)
    response = text_upload(import_client, assignment, content)
    assert response.status_code == 422, response.text
    assert session.scalar(select(func.count()).select_from(File)) == 0
