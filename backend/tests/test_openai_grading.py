import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db import get_session
from backend.app.domain.grading import Evidence
from backend.app.domain.requests import TypedAnswer
from backend.app.domain.rubric import Question
from backend.app.main import app
from backend.app.models import Attempt, ProviderCall, Run
from backend.app.providers import openai_grader
from backend.app.providers.openai_grader import OpenAIGrader
from backend.app.providers.pricing import load_price
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, RUBRIC_ID, seed
from backend.app.services import budget, workflow

ANSWER = "SE = 4/sqrt(16) = 1."


def question():
    return Question.model_validate(
        {
            "id": "Q1",
            "type": "math",
            "prompt": "Find the standard error for SD=4 and n=16.",
            "reference_answer": "SE = SD/sqrt(n) = 4/sqrt(16) = 1.",
            "max_points": "4",
            "criteria": [
                {"id": "method", "description": "Uses SD/sqrt(n) correctly", "max_points": "2"},
                {"id": "result", "description": "Obtains standard error 1", "max_points": "2"},
            ],
        }
    )


def wire():
    return {
        "question_id": "Q1",
        "flags": [],
        "criteria": [
            {
                "criterion_id": "method",
                "points": "2.00",
                "rationale": "Correct standard-error formula.",
                "citations": [{"source_id": "s0", "quote": "4/sqrt(16)"}],
            },
            {
                "criterion_id": "result",
                "points": "2.00",
                "rationale": "Correct result.",
                "citations": [{"source_id": "s0", "quote": "= 1."}],
            },
        ],
    }


def response_body(proposal=None):
    return {
        "id": "resp_mock",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "gpt-6.2-sol",
        "output": [
            {
                "id": "msg_mock",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [
                    {
                        "type": "output_text",
                        "text": json.dumps(proposal if proposal is not None else wire()),
                        "annotations": [],
                    }
                ],
            }
        ],
        "usage": {
            "input_tokens": 100,
            "output_tokens": 60,
            "total_tokens": 160,
            "input_tokens_details": {"cached_tokens": 20},
            "output_tokens_details": {"reasoning_tokens": 10},
        },
        "parallel_tool_calls": False,
        "tools": [],
        "tool_choice": "auto",
        "temperature": 1,
        "top_p": 1,
        "metadata": {},
    }


def mock_sdk(monkeypatch, body=None, *, code=200, timeout=False, on_request=None):
    requests = []

    def handler(request):
        if request.url.path.endswith("/responses/input_tokens"):
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 1000}
            )
        requests.append(request)
        if on_request:
            on_request(request)
        if timeout:
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        return httpx.Response(
            code,
            json=body if body is not None else response_body(),
            headers={"x-request-id": "request_mock"},
        )

    def factory(settings):
        return OpenAI(
            api_key="test-only-key",
            max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    monkeypatch.setattr(openai_grader, "build_client", factory)
    return requests


def live_settings(tmp_path):
    return Settings(
        _env_file=None,
        llm_provider="openai",
        live_api_enabled=True,
        openai_api_key="test-only-key",
        storage_root=tmp_path / "storage",
        # Retain the historical two-tier profile for legacy regression coverage.
        openai_model="gpt-6.2-sol",
        openai_vision_model="gpt-5.4-mini",
        visual_grading_model="gpt-5.4-mini",
        visual_verification_model="gpt-5.4",
        visual_final_model=None,
        visual_max_attempts=2,
        recognition_models=["gpt-5.4-mini", "gpt-5.4"],
    )


@pytest.fixture
def grader_context(session, tmp_path):
    seed(session)
    tenant = get_settings().dev_tenant_id
    run = Run(
        tenant_id=tenant,
        assignment_id=ASSIGNMENT_ID,
        rubric_version_id=RUBRIC_ID,
        idempotency_key=str(uuid4()),
        spend_cap_usd=Decimal("1"),
        provider="openai",
        status="GRADING",
    )
    session.add(run)
    session.commit()
    evidence = Evidence(
        file_id=str(uuid4()),
        sha256="a" * 64,
        page=3,
        bbox=(0.1, 0.2, 0.8, 0.4),
        excerpt=ANSWER,
        text_start=100,
        text_end=100 + len(ANSWER),
    )
    settings = live_settings(tmp_path)
    return (
        OpenAIGrader(
            engine=session.get_bind().engine,
            tenant_id=tenant,
            run_id=run.id,
            run_cap=Decimal("1"),
            settings=settings,
            sources=[evidence],
        ),
        run,
        evidence,
    )


def test_structured_math_proposal_and_usage_accounting(session, grader_context, monkeypatch):
    grader, run, evidence = grader_context
    requests = mock_sdk(monkeypatch)
    result = grader.grade(question(), TypedAnswer(question_id="Q1", text=ANSWER), evidence)
    assert [c.points for c in result.criteria] == [Decimal("2"), Decimal("2")]
    assert result.flags == ["AI_PROPOSAL_REVIEW"]
    cited = result.criteria[1].evidence[0]
    assert cited.page == 3 and cited.text_start == 100 + ANSWER.index("= 1.")
    assert cited.text_end == cited.text_start + 4
    assert cited.bbox == evidence.bbox
    assert len(requests) == 1
    payload = json.loads(requests[0].content)
    assert payload["store"] is False and payload["tools"] == []
    assert payload["service_tier"] == "default"
    assert payload["text"]["format"]["strict"] is True
    assert "reference_answer" in payload["input"][0]["content"]
    assert "student pseudonym" not in requests[0].content.decode()
    row = session.scalar(select(ProviderCall))
    assert row.status == "SUCCEEDED"
    assert row.usage_cost_usd == Decimal("0.000762000")
    assert row.usage["output_tokens_details"]["reasoning_tokens"] == 10
    assert row.request_id == "request_mock" and row.response_id == "resp_mock"
    assert budget.totals(session, run.tenant_id, run.id)["unreconciled_calls"] == 0


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_question",
        "missing_criterion",
        "duplicate_criterion",
        "out_of_bounds",
        "increment",
        "invented_quote",
        "unknown_source",
        "empty_quote",
        "no_citation",
        "no_rationale",
        "nan",
        "numeric_points",
        "extra_field",
    ],
)
def test_invalid_proposals_go_to_review_but_keep_charges(
    session, grader_context, monkeypatch, fault
):
    proposal = wire()
    target = proposal["criteria"][0]
    if fault == "wrong_question":
        proposal["question_id"] = "Q99"
    elif fault == "missing_criterion":
        proposal["criteria"].pop()
    elif fault == "duplicate_criterion":
        proposal["criteria"][1]["criterion_id"] = "method"
    elif fault == "out_of_bounds":
        target["points"] = "3.00"
    elif fault == "increment":
        target["points"] = "0.25"
    elif fault == "invented_quote":
        target["citations"][0]["quote"] = "invented answer"
    elif fault == "unknown_source":
        target["citations"][0]["source_id"] = "s99"
    elif fault == "empty_quote":
        target["citations"][0]["quote"] = ""
    elif fault == "no_citation":
        target["citations"] = []
    elif fault == "no_rationale":
        target["rationale"] = ""
    elif fault == "nan":
        target["points"] = "NaN"
    elif fault == "numeric_points":
        target["points"] = 2.0
    elif fault == "extra_field":
        proposal["approve"] = True
    mock_sdk(monkeypatch, response_body(proposal))
    grader, _, source = grader_context
    result = grader.grade(question(), TypedAnswer(question_id="Q1", text=ANSWER), source)
    assert result.flags == ["INVALID_PROVIDER_OUTPUT"]
    assert all(c.points is None for c in result.criteria)
    row = session.scalar(select(ProviderCall))
    assert row.status == "FAILED" and row.usage_cost_usd > 0


@pytest.mark.parametrize(
    "fault,flag,uncertain",
    [
        ("refusal", "PROVIDER_REFUSAL", False),
        ("incomplete", "PROVIDER_INCOMPLETE", False),
        ("missing_usage", "PROVIDER_USAGE_UNCERTAIN", True),
        ("model_mismatch", "PROVIDER_USAGE_UNCERTAIN", True),
        ("over_reservation", "COST_RESERVATION_EXCEEDED", False),
    ],
)
def test_provider_outcomes_preserve_usage(
    session, grader_context, monkeypatch, fault, flag, uncertain
):
    body = response_body()
    if fault == "refusal":
        body["output"][0]["content"] = [{"type": "refusal", "refusal": "Refused"}]
    elif fault == "incomplete":
        body["status"] = "incomplete"
    elif fault == "missing_usage":
        body["usage"] = None
    elif fault == "model_mismatch":
        body["model"] = "unconfigured-model"
    elif fault == "over_reservation":
        body["usage"].update(input_tokens=1000000, total_tokens=1000060)
    mock_sdk(monkeypatch, body)
    grader, run, source = grader_context
    result = grader.grade(question(), TypedAnswer(question_id="Q1", text=ANSWER), source)
    assert result.flags == [flag]
    row = session.scalar(select(ProviderCall))
    assert (row.usage_cost_usd is None) == uncertain
    totals = budget.totals(session, run.tenant_id, run.id)
    assert totals["unreconciled_calls"] == int(uncertain)
    if uncertain:
        assert totals["actual_cost_usd"] is None and Decimal(totals["reserved_cost_usd"]) > 0


@pytest.mark.parametrize("timeout", [False, True])
def test_failed_requests_hold_budget_without_automatic_retries(
    session, grader_context, monkeypatch, timeout
):
    requests = mock_sdk(
        monkeypatch,
        {"error": {"message": "synthetic rate limit", "type": "rate_limit"}},
        code=429,
        timeout=timeout,
    )
    grader, _, source = grader_context
    result = grader.grade(question(), TypedAnswer(question_id="Q1", text=ANSWER), source)
    assert result.flags == ["PROVIDER_TIMEOUT" if timeout else "PROVIDER_RATE_LIMIT"]
    assert len(requests) == 1
    row = session.scalar(select(ProviderCall))
    assert row.status == "UNCERTAIN" and row.usage_cost_usd is None


@pytest.mark.parametrize(
    "case", ["disabled", "missing_prompt", "missing_reference", "dependency", "budget"]
)
def test_no_call_when_local_preconditions_fail(session, grader_context, monkeypatch, case):
    requests = mock_sdk(monkeypatch)
    grader, _, source = grader_context
    q = question()
    if case == "disabled":
        grader.settings = Settings(_env_file=None)
    elif case == "missing_prompt":
        q.prompt = ""
    elif case == "missing_reference":
        q.reference_answer = None
    elif case == "dependency":
        q.depends_on = ["Q0"]
    elif case == "budget":
        grader.run_cap = Decimal("0.000001")
    result = grader.grade(q, TypedAnswer(question_id="Q1", text=ANSWER), source)
    assert all(c.points is None for c in result.criteria)
    assert not requests
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0


def test_reservations_release_unused_capacity_and_finished_calls_are_immutable(
    session, grader_context
):
    _, run, _ = grader_context
    arguments = dict(
        engine=session.get_bind().engine,
        tenant_id=run.tenant_id,
        run_id=run.id,
        run_cap=Decimal("1"),
        monthly_cap=Decimal("1"),
        model="gpt-6.2-sol",
        prompt_version="test",
        input_hash="a" * 64,
        pricing=load_price("gpt-6.2-sol").snapshot,
    )
    first = budget.reserve(**arguments, amount=Decimal("0.6"))
    with pytest.raises(budget.BudgetExceeded):
        budget.reserve(**arguments, amount=Decimal("0.5"))
    budget.finish(
        session.get_bind().engine,
        first,
        usage_cost=Decimal("0.1"),
        usage={},
        request_id=None,
        response_id=None,
        response_model=None,
        result=None,
        error_code=None,
    )
    budget.reserve(**arguments, amount=Decimal("0.5"))
    with pytest.raises(IntegrityError):
        session.execute(text("UPDATE provider_calls SET reserved_usd = 0"))
    session.rollback()


def test_pricing_expiry_and_unlisted_models_fail_closed():
    with pytest.raises(ValueError):
        load_price("gpt-6.2-sol", today=date(2027, 2, 1))
    with pytest.raises(ValueError):
        load_price("unlisted", today=date(2026, 12, 24))


def test_unresolved_old_month_charges_still_hold_monthly_budget(session, grader_context):
    _, run, _ = grader_context
    session.add(
        ProviderCall(
            tenant_id=run.tenant_id,
            run_id=run.id,
            billing_month="2025-01",
            status="UNCERTAIN",
            model="gpt-6.2-sol",
            prompt_version="test",
            input_hash="a" * 64,
            pricing=load_price("gpt-6.2-sol").snapshot,
            reserved_usd=Decimal("0.8"),
        )
    )
    session.commit()
    with pytest.raises(budget.BudgetExceeded):
        budget.reserve(
            session.get_bind().engine,
            tenant_id=run.tenant_id,
            run_id=run.id,
            run_cap=Decimal("2"),
            monthly_cap=Decimal("1"),
            amount=Decimal("0.3"),
            model="gpt-6.2-sol",
            prompt_version="test",
            input_hash="b" * 64,
            pricing=load_price("gpt-6.2-sol").snapshot,
        )


@pytest.fixture
def live_client(session, monkeypatch, tmp_path):
    settings = live_settings(tmp_path)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    seed(session)
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def setup_math(client, *, count=1):
    assignment = client.post(
        "/api/v1/assignments",
        json={"course_id": str(COURSE_ID), "title": "Math integration test", "max_points": "4"},
    ).json()
    rubric = client.post(
        f"/api/v1/assignments/{assignment['id']}/rubrics",
        json={"max_points": "4", "questions": [question().model_dump(mode="json")]},
    ).json()
    approved = client.post(f"/api/v1/rubrics/{rubric['id']}/approve", json={"expected_revision": 1})
    assert approved.status_code == 200, approved.text
    identifiers = []
    for i in range(count):
        response = client.post(
            f"/api/v1/assignments/{assignment['id']}/submissions",
            json={
                "pseudonym": f"private-student-{i}",
                "idempotency_key": f"upload-{i}",
                "answers": [{"question_id": "Q1", "text": ANSWER}],
            },
        )
        assert response.status_code == 201, response.text
        identifiers.append(response.json()["id"])
    return assignment["id"], {
        "rubric_version_id": rubric["id"],
        "submission_ids": identifiers,
        "idempotency_key": "math-run",
        "provider": "openai",
        "routing_policy": "legacy",
        "allow_live": True,
        "content_authorized": True,
    }


def test_live_pipeline_with_mock_transport_and_multiple_submissions(
    live_client, session, monkeypatch
):
    identifier, payload = setup_math(live_client, count=2)

    def check_reservation(request):
        assert "private-student" not in request.content.decode()
        with Session(session.get_bind().engine) as probe:
            assert (
                probe.scalar(
                    select(func.count())
                    .select_from(ProviderCall)
                    .where(ProviderCall.status == "RESERVED")
                )
                == 1
            )
            assert probe.scalar(select(func.count()).select_from(Attempt)) == 0

    requests = mock_sdk(monkeypatch, on_request=check_reservation)
    result = live_client.post(f"/api/v1/assignments/{identifier}/runs", json=payload)
    assert result.status_code == 202, result.text
    job = result.json()
    assert job["status"] == "COMPLETED" and job["simulated"] is False
    assert job["provider_call_count"] == 2 and Decimal(job["actual_cost_usd"]) > 0
    grades = live_client.get(f"/api/v1/submissions/{payload['submission_ids'][0]}/grades").json()
    assert grades["total"] == "4.00" and grades["status"] == "REVIEW_REQUIRED"
    assert grades["questions"][0]["attempts"][0]["provider"] == "openai"
    assert "AI_PROPOSAL_REVIEW" in grades["questions"][0]["review"]["reason"]
    assert (
        live_client.post(f"/api/v1/assignments/{identifier}/runs", json=payload).json()["id"]
        == job["id"]
    )
    assert len(requests) == 2


@pytest.mark.parametrize("field", ["allow_live", "content_authorized"])
def test_per_run_live_authorization_required(live_client, session, monkeypatch, field):
    identifier, payload = setup_math(live_client)
    payload[field] = False
    requests = mock_sdk(monkeypatch)
    result = live_client.post(f"/api/v1/assignments/{identifier}/runs", json=payload)
    assert result.status_code == 422 and not requests
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0


def test_kill_switch_blocks_live_runs(live_client, monkeypatch):
    identifier, payload = setup_math(live_client)
    monkeypatch.setattr(workflow, "get_settings", lambda: Settings(_env_file=None))
    requests = mock_sdk(monkeypatch)
    assert (
        live_client.post(f"/api/v1/assignments/{identifier}/runs", json=payload).status_code == 403
    )
    assert not requests


def test_usage_record_survives_grade_transaction_failure(live_client, session, monkeypatch):
    identifier, payload = setup_math(live_client)
    original = workflow.grade_submission

    def fail_persistence(*args, **kwargs):
        if kwargs.get("prepared") is not None:
            raise RuntimeError("synthetic persistence failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(workflow, "grade_submission", fail_persistence)
    requests = mock_sdk(monkeypatch)
    result = live_client.post(f"/api/v1/assignments/{identifier}/runs", json=payload)
    assert result.status_code == 500
    call = session.scalar(select(ProviderCall))
    assert call.status == "SUCCEEDED" and call.usage_cost_usd > 0
    replay = live_client.post(f"/api/v1/assignments/{identifier}/runs", json=payload).json()
    assert replay["status"] == "FAILED" and Decimal(replay["actual_cost_usd"]) > 0
    assert len(requests) == 1


def test_imported_question_context_in_approved_reference_does_not_require_duplicate_prompt(
    grader_context, monkeypatch
):
    grader, _, source = grader_context
    requests = mock_sdk(monkeypatch)
    imported = question()
    imported.reference_answer = (
        "Question 1 (4 marks)\n" + imported.prompt + "\n" + imported.reference_answer
    )
    imported.prompt = ""
    result = grader.grade(imported, TypedAnswer(question_id="Q1", text=ANSWER), source)
    assert len(requests) == 1
    assert all(score.points is not None for score in result.criteria)
    assert imported.prompt == ""


def test_reference_for_another_question_cannot_fill_missing_question_context(
    grader_context, monkeypatch
):
    grader, _, source = grader_context
    requests = mock_sdk(monkeypatch)
    imported = question()
    imported.reference_answer = "Question 2 (4 marks)\n" + imported.reference_answer
    imported.prompt = ""
    result = grader.grade(imported, TypedAnswer(question_id="Q1", text=ANSWER), source)
    assert requests == []
    assert result.flags == ["APPROVED_CONTEXT_MISSING"]
