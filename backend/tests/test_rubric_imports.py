import copy
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.main import app
from backend.app.models import Assignment, Membership, RubricImport, RubricVersion
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, seed
from backend.app.services import workflow
from backend.app.services.rubric_imports import propose
from backend.tests.test_documents import make_pdf


@pytest.fixture
def import_client(session, monkeypatch, tmp_path):
    settings = get_settings().model_copy(update={"storage_root": tmp_path / "storage"})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    seed(session)
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


SCHEME = "Q1 (4 marks)\nCorrect method [2 marks]\nCorrect result [2 marks]"


def upload(client, raw=None, token="scheme-1", assignment=ASSIGNMENT_ID, mime="application/pdf"):
    return client.post(
        f"/api/v1/assignments/{assignment}/rubric-imports",
        content=raw if raw is not None else make_pdf([SCHEME]),
        headers={"Content-Type": mime, "Idempotency-Key": token},
    )


def draft(document):
    rubric = copy.deepcopy(document["proposal"]["rubric"])
    rubric["source"] = {
        "document_id": document["id"],
        "sha256": document["sha256"],
        "reviewed": False,
        "references": document["proposal"]["references"],
    }
    return rubric


def new_assignment(client, maximum="4"):
    response = client.post(
        "/api/v1/assignments",
        json={
            "course_id": str(COURSE_ID),
            "title": "Synthetic marking scheme",
            "max_points": maximum,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_import_draft_review_approval_and_private_original(import_client, session):
    assignment = new_assignment(import_client)
    raw = make_pdf([SCHEME, "Reference: use either permitted method."])
    response = upload(import_client, raw, assignment=assignment)
    assert response.status_code == 201, response.text
    document = response.json()
    assert (
        session.scalar(select(RubricVersion).where(RubricVersion.assignment_id == UUID(assignment)))
        is None
    )
    assert document["proposal"]["rubric"]["max_points"] == "4"
    assert document["proposal"]["rubric"]["questions"][0]["prompt"] == ""
    source = f"/api/v1/rubric-imports/{document['id']}"
    assert import_client.get(source).json() == document
    assert len(import_client.get(f"/api/v1/assignments/{assignment}/rubric-imports").json()) == 1
    original = import_client.get(source + "/source")
    assert original.content == raw
    assert original.headers["cache-control"] == "private, no-store"
    assert "attachment;" in original.headers["content-disposition"]
    assert import_client.get(source + "/pages/2/preview").content.startswith(b"\x89PNG")
    assert import_client.get(source + "/pages/99/preview").status_code == 404
    rubric = draft(document)
    saved = import_client.post(f"/api/v1/assignments/{assignment}/rubrics", json=rubric)
    assert saved.status_code == 201, saved.text
    version = saved.json()
    path = f"/api/v1/rubrics/{version['id']}"
    rubric["unresolved_flags"] = []  # Clearing a flag alone cannot bypass source review.
    update = import_client.patch(
        path, json={"expected_revision": version["revision"], "rubric": rubric}
    )
    assert update.status_code == 200, update.text
    version = update.json()
    assert (
        import_client.post(
            path + "/approve", json={"expected_revision": version["revision"]}
        ).status_code
        == 422
    )
    rubric["source"]["reviewed"] = True
    update = import_client.patch(
        path, json={"expected_revision": version["revision"], "rubric": rubric}
    )
    assert update.status_code == 200, update.text
    version = update.json()
    approved = import_client.post(
        path + "/approve", json={"expected_revision": version["revision"]}
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["state"] == "APPROVED"
    assert (
        import_client.patch(
            path, json={"expected_revision": approved.json()["revision"], "rubric": rubric}
        ).status_code
        == 409
    )
    row = session.get(RubricImport, UUID(document["id"]))
    with pytest.raises(ValueError, match="append-only"):
        row.request_hash = "0" * 64
        session.flush()
    session.rollback()
    with pytest.raises(IntegrityError):
        session.execute(
            text("DELETE FROM rubric_imports WHERE id = :id"), {"id": UUID(document["id"]).hex}
        )
    session.rollback()


def test_import_idempotency_validation_and_unsupported_layout(import_client):
    raw = make_pdf([SCHEME])
    document = upload(import_client, raw).json()
    assert upload(import_client, raw).json()["id"] == document["id"]
    assert upload(import_client, make_pdf(["Other"])).status_code == 409
    assert upload(import_client, b"bad", "bad").status_code == 415
    assert upload(import_client, raw, "mime", mime="image/png").status_code == 415
    assert upload(import_client, make_pdf(encrypted=True), "encrypted").status_code == 422
    assert upload(import_client, b"%PDF-malformed", "malformed").status_code == 422
    unsupported = upload(
        import_client, make_pdf(["Method 2 points; result unspecified"]), "unsupported"
    ).json()
    assert unsupported["proposal"]["rubric"] is None
    assert "NO_RECOGNIZED_QUESTION_HEADINGS" in unsupported["proposal"]["flags"]
    scan = upload(import_client, make_pdf(image_only=True), "scan").json()
    assert scan["proposal"]["rubric"] is None
    assert "NO_EXTRACTABLE_TEXT" in scan["extraction"]["pages"][0]["flags"]


def test_source_scope_forged_citations_and_removal(import_client):
    first = new_assignment(import_client)
    second = new_assignment(import_client)
    doc = upload(import_client, assignment=first).json()
    rubric = draft(doc)
    assert (
        import_client.post(f"/api/v1/assignments/{second}/rubrics", json=rubric).status_code == 422
    )
    path = f"/api/v1/assignments/{first}/rubrics"
    for change in [
        lambda r: r["source"].update(sha256="0" * 64),
        lambda r: r["source"]["references"][0].update(page=999),
        lambda r: r["source"]["references"][0].update(end=999999),
        lambda r: r["source"]["references"][0].update(question_id="unknown"),
    ]:
        invalid = copy.deepcopy(rubric)
        change(invalid)
        assert import_client.post(path, json=invalid).status_code == 422
    saved = import_client.post(path, json=rubric).json()
    rubric["source"] = None
    assert (
        import_client.patch(
            f"/api/v1/rubrics/{saved['id']}",
            json={"expected_revision": saved["revision"], "rubric": rubric},
        ).status_code
        == 422
    )
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), uuid4())
    try:
        assert import_client.get(f"/api/v1/rubric-imports/{doc['id']}").status_code == 404
        assert import_client.get(f"/api/v1/rubric-imports/{doc['id']}/source").status_code == 404
        assert (
            import_client.get(f"/api/v1/rubric-imports/{doc['id']}/pages/1/preview").status_code
            == 404
        )
        assert upload(import_client, assignment=first).status_code == 404
    finally:
        app.dependency_overrides.pop(get_actor)


def test_viewer_and_archived_assignment_cannot_import(import_client, session):
    owner = session.get(Assignment, ASSIGNMENT_ID)
    owner.status = "ARCHIVED"
    session.commit()
    assert upload(import_client).status_code == 409
    owner.status = "DRAFT"
    membership = Membership(
        tenant_id=get_settings().dev_tenant_id,
        user_id=get_settings().dev_user_id,
        course_id=COURSE_ID,
        role="viewer",
    )
    session.add(membership)
    # Seed owner bypasses membership roles; remove ownership in this synthetic transaction.
    from backend.app.models import Course, User

    stranger = User(tenant_id=get_settings().dev_tenant_id, display_name="Synthetic owner")
    session.add(stranger)
    session.flush()
    session.get(Course, COURSE_ID).owner_id = stranger.id
    membership.role = "viewer"
    session.commit()
    assert upload(import_client).status_code == 404


@pytest.mark.parametrize(
    "content,flag",
    [
        ("Q1 (4 marks)\nMethod [2 marks]", "Q1:CRITERION_TOTAL_MISMATCH"),
        ("Q1 (4 marks)\nUnallocated answer", "Q1:MANUAL_MARK_ALLOCATION_REQUIRED"),
        (SCHEME + "\nQ2 (2 marks)\nUnallocated answer", "Q2:MANUAL_MARK_ALLOCATION_REQUIRED"),
        (SCHEME + "\n" + SCHEME, "INVALID_OR_DUPLICATE_QUESTION_STRUCTURE"),
        (
            "Q1 (4 marks)\nMethod [2 marks] or [4 marks]\nResult [4 marks]",
            "Q1:AMBIGUOUS_CRITERION_MARKS",
        ),
    ],
)
def test_ambiguous_allocations_never_become_partial_rubrics(content, flag):
    lines, offset = [], 0
    for line in content.splitlines():
        lines.append({"text": line, "start": offset, "end": offset + len(line)})
        offset += len(line) + 1
    result = propose({"pages": [{"number": 1, "lines": lines}]}, Decimal("4"))
    assert result["rubric"] is None
    assert flag in result["flags"]


def test_wrapped_marks_preserve_all_questions_prompts_and_original_citations():
    # Layout examples are synthetic; the instructor's private key is not a fixture.
    pages = [
        "Question 1 (6 points)\n(a) Explain the first\nstep. [2\npoints]\n"
        "Solution: sample explanation.\nPartial credit: 1 pt for identifying the method.\n"
        "(b) Explain another\nstep.\n[4 points]",
        "Question 2 (4\nmarks)\n(a) State a result [2 marks]\n(b) Justify the result [2 marks]",
    ]
    extraction = {"pages": []}
    for number, content in enumerate(pages, start=1):
        lines, offset = [], 0
        for line in content.splitlines():
            lines.append({"text": line, "start": offset, "end": offset + len(line)})
            offset += len(line) + 1
        extraction["pages"].append({"number": number, "text": content, "lines": lines})
    original = copy.deepcopy(extraction)
    proposal = propose(extraction, Decimal("10"))
    assert proposal["flags"] == []
    assert proposal["parser"] == "explicit-marks-v3"
    assert extraction == original
    rubric = proposal["rubric"]
    assert rubric["max_points"] == "10"
    assert rubric["unresolved_flags"] == ["SOURCE_REVIEW_REQUIRED"]
    assert [(q["id"], q["max_points"]) for q in rubric["questions"]] == [("Q1", "6"), ("Q2", "4")]
    first = rubric["questions"][0]
    assert [c["description"] for c in first["criteria"]] == [
        "(a) Explain the first step.",
        "(b) Explain another step.",
    ]
    assert [c["max_points"] for c in first["criteria"]] == ["2", "4"]
    assert first["reference_answer"] == pages[0]
    assert len(proposal["references"]) == sum(len(p["lines"]) for p in extraction["pages"])
    for reference in proposal["references"]:
        page = extraction["pages"][reference["page"] - 1]
        assert page["text"][reference["start"] : reference["end"]] in {
            line["text"] for line in page["lines"]
        }


@pytest.mark.parametrize(
    "broken",
    [
        "Q1 (4 marks)\nMethod [2\npoints]\nResult without marks",
        "Q1 (4 marks)\nMethod [2\npoints] or [4 points]\nResult [4 marks]",
        "Q1 (4 marks)\n[4 marks]",
    ],
)
def test_wrapping_does_not_fill_missing_or_ambiguous_marks(broken):
    lines = [
        {"text": line, "start": i * 100, "end": i * 100 + len(line)}
        for i, line in enumerate(broken.splitlines())
    ]
    proposal = propose({"pages": [{"number": 1, "lines": lines}]}, Decimal("4"))
    assert proposal["rubric"] is None
    assert proposal["flags"]


def test_saved_import_gets_fresh_suggestions_without_rewriting_history(
    import_client, session, monkeypatch
):
    from backend.app.services import rubric_imports

    assignment = new_assignment(import_client)
    legacy = {
        "parser": "explicit-marks-v1",
        "rubric": None,
        "references": [],
        "flags": ["Q1:CRITERION_TOTAL_MISMATCH"],
        "review_notes": ["Review required"],
    }
    raw = make_pdf([SCHEME])
    with monkeypatch.context() as scoped:
        scoped.setattr(rubric_imports, "propose", lambda *args: copy.deepcopy(legacy))
        document = upload(import_client, raw, assignment=assignment).json()
    result = import_client.get(f"/api/v1/rubric-imports/{document['id']}").json()
    assert result["proposal"] == legacy
    assert result["current_proposal"]["rubric"]["max_points"] == "4"
    assert result["current_proposal"]["rubric"]["unresolved_flags"] == ["SOURCE_REVIEW_REQUIRED"]
    session.expire_all()
    assert session.get(RubricImport, UUID(document["id"])).proposal == legacy
    assert (
        session.scalar(select(RubricVersion).where(RubricVersion.assignment_id == UUID(assignment)))
        is None
    )
    replay = upload(import_client, raw, assignment=assignment).json()
    assert replay == result


def test_wrapped_pdf_upload_produces_complete_source_linked_draft(import_client):
    assignment = new_assignment(import_client, maximum="10")
    raw = make_pdf(
        [
            "Question 1 (6 points)\n(a) Explain a method [2\npoints]\n"
            "(b) Apply the method\n[4 points]",
            "Question 2 (4 points)\n(a) State a conclusion [4 points]",
        ]
    )
    response = upload(import_client, raw, assignment=assignment)
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["proposal"]["flags"] == []
    rubric = draft(document)
    assert rubric["max_points"] == "10"
    assert len(rubric["questions"]) == 2
    assert {reference["page"] for reference in rubric["source"]["references"]} == {1, 2}
    saved = import_client.post(f"/api/v1/assignments/{assignment}/rubrics", json=rubric)
    assert saved.status_code == 201, saved.text
    version = saved.json()
    assert (
        import_client.post(
            f"/api/v1/rubrics/{version['id']}/approve",
            json={"expected_revision": version["revision"]},
        ).status_code
        == 422
    )
    assert import_client.get(f"/api/v1/rubric-imports/{document['id']}/source").content == raw


def test_postgres_marking_scheme_workflow_and_guards(monkeypatch, tmp_path):
    import os

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("Disposable PostgreSQL not configured")
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    settings = get_settings().model_copy(update={"storage_root": tmp_path / "storage"})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    try:
        with Session(engine) as session:
            seed(session)
            app.dependency_overrides[get_session] = lambda: session
            with TestClient(app) as client:
                assignment = new_assignment(client)
                raw = make_pdf([SCHEME])
                result = upload(client, raw, assignment=assignment)
                assert result.status_code == 201, result.text
                doc = result.json()
                assert upload(client, raw, assignment=assignment).json()["id"] == doc["id"]
                rubric = draft(doc)
                rubric["source"]["reviewed"] = True
                rubric["unresolved_flags"] = []
                result = client.post(f"/api/v1/assignments/{assignment}/rubrics", json=rubric)
                assert result.status_code == 201, result.text
                version = result.json()
                assert (
                    client.post(
                        f"/api/v1/rubrics/{version['id']}/approve",
                        json={"expected_revision": version["revision"]},
                    ).status_code
                    == 200
                )
                for statement in (
                    "UPDATE rubric_imports SET request_hash = 'changed'",
                    "DELETE FROM rubric_imports",
                ):
                    with pytest.raises(IntegrityError):
                        session.execute(text(statement))
                    session.rollback()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


@pytest.mark.parametrize("entry", ["Q1) a 1 mark", "Q1: a [1 mark]", "Question 1 a (1 point)"])
def test_single_line_answer_keys_keep_explicit_choice_marks_and_references(entry):
    text = entry + "\nQ2) b 1 mark\nQ3) c 1 mark"
    lines, offset = [], 0
    for line in text.splitlines():
        lines.append({"text": line, "start": offset, "end": offset + len(line)})
        offset += len(line) + 1
    result = propose({"pages": [{"number": 1, "lines": lines}]}, Decimal("3"))
    assert result["flags"] == []
    assert [q["expected"]["choice"] for q in result["rubric"]["questions"]] == ["A", "B", "C"]
    assert all(q["type"] == "mcq" and q["max_points"] == "1" for q in result["rubric"]["questions"])
    assert len(result["references"]) == 3
    assert result["references"][0] == {
        "question_id": "Q1",
        "page": 1,
        "start": 0,
        "end": len(entry),
    }


@pytest.mark.parametrize(
    "entry", ["Q1) a", "Q1) 1 mark", "Q1) a -1 mark", "Q1) a 0 marks", "Q1) a 1 mark or b 2 marks"]
)
def test_shorthand_never_invents_missing_or_ambiguous_answers_and_marks(entry):
    result = propose(
        {"pages": [{"number": 1, "lines": [{"text": entry, "start": 0, "end": len(entry)}]}]},
        Decimal("1"),
    )
    assert result["rubric"] is None and result["flags"]
