import copy
import json
import os
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.db import get_session
from backend.app.domain.rubric import Rubric
from backend.app.main import app
from backend.app.models import Membership, RubricAIRequest, Run
from backend.app.providers.pricing import load_price
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, RUBRIC_ID, seed
from backend.app.services import budget, rubric_ai, workflow
from backend.tests.test_documents import make_pdf
from backend.tests.test_openai_grading import live_settings, mock_sdk, response_body
from backend.tests.test_rubric_imports import new_assignment, upload

TEXT = "Problem A: Find SE for SD=4 and n=16.\nUse SD/sqrt(n): 2 marks.\nResult 1: 2 marks."


def wire():
    return {
        "questions": [
            {
                "id": "Q1",
                "type": "math",
                "prompt": "Find SE for SD=4 and n=16.",
                "reference_answer": "SE=4/sqrt(16)=1",
                "max_points": "4",
                "criteria": [
                    {
                        "id": "method",
                        "description": "Use SD/sqrt(n)",
                        "max_points": "2",
                        "increment": None,
                        "citations": [{"source_id": "p1", "quote": "Use SD/sqrt(n): 2 marks."}],
                    },
                    {
                        "id": "result",
                        "description": "Result 1",
                        "max_points": "2",
                        "increment": None,
                        "citations": [{"source_id": "p1", "quote": "Result 1: 2 marks."}],
                    },
                ],
                "depends_on": [],
                "policy": {
                    "show_work": None,
                    "follow_through": None,
                    "alternative_methods": None,
                    "require_units": None,
                },
                "expected": None,
                "citations": [
                    {"source_id": "p1", "quote": "Problem A: Find SE for SD=4 and n=16."}
                ],
            }
        ],
        "gaps": [
            {"question_id": "Q1", "description": "Confirm whether equivalent methods are allowed."}
        ],
        "pages": [{"source_id": "p1", "disposition": "used"}],
    }


@pytest.fixture
def ai_context(session, monkeypatch, tmp_path):
    settings = live_settings(tmp_path)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    seed(session)
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            assignment = new_assignment(client)
            result = upload(client, make_pdf([TEXT]), assignment=assignment)
            assert result.status_code == 201, result.text
            doc = result.json()
            assert doc["proposal"]["rubric"] is None  # General layout needs the model adapter.
            yield client, doc, assignment, settings
    finally:
        app.dependency_overrides.clear()


def request(client, doc, **overrides):
    data = {
        "idempotency_key": "one-request",
        "spend_cap_usd": "1",
        "allow_live": True,
        "content_authorized": True,
        **overrides,
    }
    return client.post(f"/api/v1/rubric-imports/{doc['id']}/ai-drafts", json=data)


def as_draft(job, doc):
    value = copy.deepcopy(job["proposal"]["draft"])
    value["source"] = {
        "document_id": doc["id"],
        "sha256": doc["sha256"],
        "ai_request_id": job["id"],
        "reviewed": True,
        "references": job["proposal"]["references"],
        "gap_resolutions": {},
    }
    return value


def test_general_layout_drafting_exact_evidence_gap_resolution_approval(
    ai_context, session, monkeypatch
):
    client, doc, assignment, _ = ai_context
    calls = mock_sdk(monkeypatch, response_body(wire()))
    result = request(client, doc)
    assert result.status_code == 201, result.text
    job = result.json()
    assert job["status"] == "COMPLETED" and len(calls) == 1
    assert job["provider_call_count"] == 1 and Decimal(job["actual_cost_usd"]) > 0
    assert job["reserved_cost_usd"] == "0" and job["unreconciled_calls"] == 0
    payload = json.loads(calls[0].content)
    assert payload["store"] is False and payload["tools"] == []
    assert payload["text"]["format"]["strict"] is True
    assert payload["text"]["format"]["name"] == "rubric_draft"
    user_data = json.loads(payload["input"][0]["content"])
    assert set(user_data) == {"assignment_maximum", "pages"}
    assert user_data["pages"][0]["source_id"] == "p1"
    for citation in job["proposal"]["citations"]:
        page = doc["extraction"]["pages"][citation["page"] - 1]
        assert page["text"][citation["start"] : citation["end"]] == citation["quote"]
    assert request(client, doc).json()["id"] == job["id"] and len(calls) == 1
    assert request(client, doc, spend_cap_usd="0.5").status_code == 409
    assert client.get(f"/api/v1/rubric-ai-drafts/{job['id']}").json() == job
    assert client.get(f"/api/v1/rubric-imports/{doc['id']}/ai-drafts").json() == [job]
    rubric = as_draft(job, doc)
    rubric["unresolved_flags"] = []  # Cannot clear flags to bypass persisted gap review.
    result = client.post(f"/api/v1/assignments/{assignment}/rubrics", json=rubric)
    assert result.status_code == 201, result.text
    version = result.json()
    path = f"/api/v1/rubrics/{version['id']}"
    assert (
        client.post(path + "/approve", json={"expected_revision": version["revision"]}).status_code
        == 422
    )
    rubric["source"]["gap_resolutions"] = {
        g["id"]: "Confirmed the allocation and policy against the original."
        for g in job["proposal"]["gaps"]
    }
    updated = client.patch(path, json={"expected_revision": version["revision"], "rubric": rubric})
    assert updated.status_code == 200, updated.text
    version = updated.json()
    assert (
        client.post(path + "/approve", json={"expected_revision": version["revision"]}).status_code
        == 200
    )
    row = session.get(RubricAIRequest, UUID(job["id"]))
    with pytest.raises(ValueError, match="immutable"):
        row.model = "changed"
        session.flush()
    session.rollback()
    with pytest.raises(IntegrityError):
        session.execute(text("UPDATE rubric_ai_requests SET status = 'STARTED'"))
    session.rollback()


def test_kill_switch_consents_roles_and_source_link_scope(ai_context, monkeypatch):
    client, doc, assignment, settings = ai_context
    calls = mock_sdk(monkeypatch, response_body(wire()))
    monkeypatch.setattr(
        workflow,
        "get_settings",
        lambda: settings.model_copy(update={"live_api_enabled": False, "llm_provider": "fake"}),
    )
    assert request(client, doc).status_code == 409 and not calls
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    assert request(client, doc, allow_live=False).status_code == 422
    assert request(client, doc, content_authorized=False).status_code == 422
    assert request(client, doc, spend_cap_usd="6").status_code == 422
    job = request(client, doc).json()
    other = upload(client, make_pdf([TEXT]), token="other", assignment=assignment).json()
    rubric = as_draft(job, other)
    assert client.post(f"/api/v1/assignments/{assignment}/rubrics", json=rubric).status_code == 422
    rubric = as_draft(job, doc)
    rubric["source"]["gap_resolutions"] = {"unknown": "Unrecognized item"}
    assert client.post(f"/api/v1/assignments/{assignment}/rubrics", json=rubric).status_code == 422
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), uuid4())
    try:
        assert request(client, doc, idempotency_key="other-tenant").status_code == 404
        assert client.get(f"/api/v1/rubric-ai-drafts/{job['id']}").status_code == 404
        assert client.get(f"/api/v1/rubric-imports/{doc['id']}/ai-drafts").status_code == 404
    finally:
        app.dependency_overrides.pop(get_actor)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "mutation",
    [
        lambda w: w["questions"][0]["criteria"][0]["citations"][0].update(
            quote="invented quotation"
        ),
        lambda w: w["questions"][0]["citations"][0].update(source_id="p999"),
        lambda w: w["questions"].append(copy.deepcopy(w["questions"][0])),
        lambda w: w["questions"][0]["criteria"].append(
            copy.deepcopy(w["questions"][0]["criteria"][0])
        ),
        lambda w: w.update(pages=[]),
        lambda w: w["pages"][0].update(disposition="reference"),
        lambda w: w["questions"][0]["criteria"][0].update(max_points="NaN"),
        lambda w: w["questions"][0]["criteria"][0].update(max_points="-1"),
        lambda w: w["questions"][0]["criteria"][0].update(max_points="1.234"),
        lambda w: w["gaps"][0].update(question_id="unknown"),
        lambda w: w["questions"][0].update(extra="forbidden"),
    ],
)
def test_invalid_or_fabricated_output_retains_known_charge(ai_context, monkeypatch, mutation):
    client, doc, _, _ = ai_context
    value = wire()
    mutation(value)
    calls = mock_sdk(monkeypatch, response_body(value))
    job = request(client, doc).json()
    assert job["status"] == "FAILED" and job["error_code"] == "INVALID_PROVIDER_OUTPUT"
    assert job["proposal"] is None and Decimal(job["actual_cost_usd"]) > 0
    assert request(client, doc).json()["id"] == job["id"] and len(calls) == 1


def test_unknown_allocations_remain_unfilled_and_invalid_totals_are_editable(
    ai_context, monkeypatch
):
    client, doc, _, _ = ai_context
    value = wire()
    value["questions"][0]["criteria"][0]["max_points"] = None
    value["questions"][0]["max_points"] = None
    mock_sdk(monkeypatch, response_body(value))
    job = request(client, doc).json()
    assert job["status"] == "COMPLETED"
    proposed = job["proposal"]["draft"]
    assert proposed["questions"][0]["max_points"] == ""
    assert proposed["questions"][0]["criteria"][0]["max_points"] == ""
    with pytest.raises(ValueError):
        Rubric.model_validate(proposed)
    assert any("missing mark allocation" in g["description"] for g in job["proposal"]["gaps"])
    value = wire()
    value["questions"][0]["max_points"] = "5"
    mock_sdk(monkeypatch, response_body(value))
    job = request(client, doc, idempotency_key="mismatch").json()
    assert job["status"] == "COMPLETED"
    assert job["proposal"]["draft"]["max_points"] == "5"
    assert any("Reconcile" in g["description"] for g in job["proposal"]["gaps"])


@pytest.mark.parametrize(
    "mode", ["timeout", "rate_limit", "incomplete", "refusal", "missing_usage"]
)
def test_failures_have_no_automatic_retry_and_preserve_cost_holds(ai_context, monkeypatch, mode):
    client, doc, _, _ = ai_context
    body = response_body(wire())
    if mode == "incomplete":
        body["status"] = "incomplete"
    if mode == "missing_usage":
        body["usage"] = None
    if mode == "refusal":
        body["output"][0]["content"] = [{"type": "refusal", "refusal": "Cannot extract"}]
    calls = mock_sdk(
        monkeypatch, body, timeout=mode == "timeout", code=429 if mode == "rate_limit" else 200
    )
    job = request(client, doc).json()
    assert job["status"] == "FAILED" and job["proposal"] is None
    if mode in {"timeout", "rate_limit", "missing_usage"}:
        assert job["actual_cost_usd"] is None and Decimal(job["reserved_cost_usd"]) > 0
        assert job["unreconciled_calls"] == 1
    else:
        assert Decimal(job["actual_cost_usd"]) > 0 and job["unreconciled_calls"] == 0
    assert request(client, doc).json()["id"] == job["id"] and len(calls) == 1


def test_budget_preflight_and_no_text_never_dispatch(ai_context, monkeypatch):
    client, doc, assignment, _ = ai_context
    calls = mock_sdk(monkeypatch, response_body(wire()))
    job = request(client, doc, spend_cap_usd="0.000001").json()
    assert job["error_code"] == "BUDGET_LIMIT" and job["provider_call_count"] == 0
    blank = upload(client, make_pdf(image_only=True), token="scan", assignment=assignment).json()
    job = request(client, blank).json()
    assert job["error_code"] == "NO_EXTRACTABLE_TEXT" and job["provider_call_count"] == 0
    assert not calls


def test_shared_monthly_cap_and_exclusive_ledger_ownership(ai_context, session):
    _, doc, _, settings = ai_context
    tenant = settings.dev_tenant_id
    pending = RubricAIRequest(
        tenant_id=tenant,
        import_id=UUID(doc["id"]),
        requested_by=settings.dev_user_id,
        idempotency_key="reservation",
        request_hash="a" * 64,
        model=settings.openai_model,
        spend_cap_usd=Decimal("1"),
    )
    run = Run(
        tenant_id=tenant,
        assignment_id=ASSIGNMENT_ID,
        rubric_version_id=RUBRIC_ID,
        idempotency_key=str(uuid4()),
        spend_cap_usd=Decimal("1"),
        provider="openai",
    )
    session.add_all([pending, run])
    session.commit()
    common = {
        "tenant_id": tenant,
        "run_cap": Decimal("1"),
        "monthly_cap": Decimal("1"),
        "amount": Decimal("0.6"),
        "model": settings.openai_model,
        "prompt_version": "test",
        "input_hash": "a" * 64,
        "pricing": load_price(settings.openai_model).snapshot,
    }
    budget.reserve(session.get_bind().engine, rubric_request_id=pending.id, **common)
    with pytest.raises(budget.BudgetExceeded):
        budget.reserve(session.get_bind().engine, run_id=run.id, **common)
    with pytest.raises(ValueError, match="one owner"):
        budget.reserve(
            session.get_bind().engine, run_id=run.id, rubric_request_id=pending.id, **common
        )


def test_ledger_proposal_survives_main_completion_failure(ai_context, session, monkeypatch):
    client, doc, _, _ = ai_context
    calls = mock_sdk(monkeypatch, response_body(wire()))
    original = rubric_ai.flow.audit

    def fail_completion(session, actor, action, *args, **kwargs):
        if action == "rubric_ai.finished":
            raise RuntimeError("Synthetic persistence failure")
        return original(session, actor, action, *args, **kwargs)

    monkeypatch.setattr(rubric_ai.flow, "audit", fail_completion)
    with pytest.raises(RuntimeError, match="persistence failure"):
        request(client, doc)
    session.rollback()
    row = session.scalar(select(RubricAIRequest))
    recovered = client.get(f"/api/v1/rubric-ai-drafts/{row.id}").json()
    assert recovered["status"] == "RECOVERABLE" and recovered["proposal"] is not None
    assert recovered["provider_call_count"] == 1 and Decimal(recovered["actual_cost_usd"]) > 0
    assert request(client, doc).json()["status"] == "RECOVERABLE" and len(calls) == 1


def test_grader_cannot_dispatch_rubric_ai(ai_context, session, monkeypatch):
    from backend.app.models import Course, User

    client, doc, _, settings = ai_context
    instructor = User(tenant_id=settings.dev_tenant_id, display_name="Synthetic instructor")
    session.add(instructor)
    session.flush()
    session.get(Course, COURSE_ID).owner_id = instructor.id
    session.add(
        Membership(
            tenant_id=settings.dev_tenant_id,
            user_id=settings.dev_user_id,
            course_id=COURSE_ID,
            role="grader",
        )
    )
    session.commit()
    calls = mock_sdk(monkeypatch, response_body(wire()))
    assert request(client, doc).status_code == 403 and not calls


def test_postgres_ai_rubric_workflow_and_history_guards(monkeypatch, tmp_path):
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("Disposable PostgreSQL not configured")
    from sqlalchemy import create_engine

    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    settings = live_settings(tmp_path)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    calls = mock_sdk(monkeypatch, response_body(wire()))
    try:
        with Session(engine) as session:
            seed(session)
            app.dependency_overrides[get_session] = lambda: session
            with TestClient(app) as client:
                assignment = new_assignment(client)
                doc = upload(client, make_pdf([TEXT]), assignment=assignment).json()
                job = request(client, doc).json()
                assert job["status"] == "COMPLETED" and len(calls) == 1
                assert request(client, doc).json()["id"] == job["id"] and len(calls) == 1
                for sql in (
                    "UPDATE rubric_ai_requests SET model = 'changed'",
                    "DELETE FROM rubric_ai_requests",
                    "UPDATE provider_calls SET rubric_request_id = NULL "
                    "WHERE rubric_request_id IS NOT NULL",
                ):
                    with pytest.raises(IntegrityError):
                        session.execute(text(sql))
                    session.rollback()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_overlapping_quote_occurrences_are_ambiguous(ai_context, monkeypatch):
    client, _, assignment, _ = ai_context
    document = upload(
        client, make_pdf([TEXT + "\naaa"]), token="overlap", assignment=assignment
    ).json()
    value = wire()
    value["questions"][0]["criteria"][0]["citations"][0]["quote"] = "aa"
    mock_sdk(monkeypatch, response_body(value))
    result = request(client, document).json()
    assert result["error_code"] == "INVALID_PROVIDER_OUTPUT" and result["proposal"] is None
