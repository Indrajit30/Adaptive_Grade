import json
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from openai import OpenAI
from sqlalchemy import func, select

from backend.app.models import ProviderCall, RecognitionJob, Run
from backend.app.providers import openai_grader
from backend.app.services import workflow
from backend.tests.test_automatic_recognition import dispatch, layout
from backend.tests.test_automatic_recognition import one_page as one_page  # noqa: F401
from backend.tests.test_automatic_recognition import start as start_reading
from backend.tests.test_openai_grading import ANSWER, mock_sdk, response_body
from backend.tests.test_openai_grading import grader_context as grader_context  # noqa: F401
from backend.tests.test_openai_grading import question as text_question
from backend.tests.test_openai_grading import wire as text_wire
from backend.tests.test_transcriptions import context as context  # noqa: F401
from backend.tests.test_transcriptions import wire as reading_wire
from backend.tests.test_visual_grading import criterion, prepared, start

MODELS = ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol"]


def configured(settings):
    return settings.model_copy(
        update={
            "openai_vision_model": MODELS[0],
            "visual_grading_model": MODELS[0],
            "visual_verification_model": MODELS[1],
            "visual_final_model": MODELS[2],
            "recognition_models": MODELS,
            "visual_max_attempts": 3,
        }
    )


def visual_mock(monkeypatch, plan):
    body = response_body()

    def respond(request):
        sent = json.loads(request.content)
        payload = json.loads(sent["input"][0]["content"][0]["text"])
        ids = [c["id"] for c in payload["approved_context"]["criteria"]]
        items = plan(sent["model"], ids)
        for item in items:
            for citation in item["citations"]:
                citation["source_id"] = payload["image_sources"][0]["source_id"]
        body["model"] = sent["model"]
        body["output"][0]["content"][0]["text"] = json.dumps(
            {"question_id": "Q1", "criteria": items}
        )

    return mock_sdk(monkeypatch, body, on_request=respond)


def cascade(context, session, monkeypatch):
    client, doc, paper, assignment, settings = prepared(context, session, monkeypatch)
    settings = configured(settings)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    return client, doc, paper, assignment, settings


@pytest.mark.parametrize("resolved_by", MODELS)
def test_only_remaining_criteria_reach_the_next_model(context, session, monkeypatch, resolved_by):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)

    def plan(model, ids):
        return [
            criterion(cid)
            if cid == "method" or MODELS.index(model) >= MODELS.index(resolved_by)
            else criterion(cid, points=None, recognition="uncertain", status="ambiguous")
            for cid in ids
        ]

    calls = visual_mock(monkeypatch, plan)
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["total"] == "4.00" and grades["status"] == "READY_FOR_APPROVAL"
    assert [json.loads(c.content)["model"] for c in calls] == MODELS[
        : MODELS.index(resolved_by) + 1
    ]
    for call in calls[1:]:
        payload = json.loads(json.loads(call.content)["input"][0]["content"][0]["text"])
        assert [c["id"] for c in payload["approved_context"]["criteria"]] == ["result"]
    assert (
        grades["questions"][0]["criteria"][0]["reason"] == "Supported by the visible student work"
    )
    assert sum(Decimal(row["known_cost_usd"]) for row in grades["cost"]["by_model"]) == Decimal(
        grades["cost"]["known_cost_usd"]
    )
    run = session.get(Run, UUID(grades["run_id"]))
    assert [
        run.options[k] for k in ["grading_model", "verification_model", "final_model"]
    ] == MODELS
    schema = json.loads(calls[0].content)["text"]["format"]["schema"]
    assert schema["$defs"]["VisualCriterion"]["properties"]["points"]["anyOf"][0]["pattern"]


def test_sol_can_adjudicate_terra_disagreement_without_regrading_clear_parts(
    context, session, monkeypatch
):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)

    def plan(model, ids):
        items = []
        for cid in ids:
            if cid == "method":
                items.append(criterion(cid))
            elif model == MODELS[0]:
                items.append(criterion(cid, points="2", flags=["OTHER_REVIEW_REQUIRED"]))
            else:
                items.append(criterion(cid, points="0" if model == MODELS[1] else "1"))
        return items

    calls = visual_mock(monkeypatch, plan)
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["total"] == "3.00"
    assert len(calls) == 3
    final = json.loads(json.loads(calls[-1].content)["input"][0]["content"][0]["text"])
    assert final["operation_phase"] == "adjudication"
    assert final["automated_review_findings"][0]["criterion_id"] == "result"
    assert "MODEL_DISAGREEMENT" in final["automated_review_findings"][0]["assessment"]["flags"]


def test_partial_credit_deduction_gets_terra_check_and_repeat_click_is_free(
    context, session, monkeypatch
):
    q = text_question().model_dump(mode="json")
    q["reference_answer"] += "\nPartial credit: award one point for a correct intermediate value."
    client, doc, paper, assignment, settings = prepared(context, session, monkeypatch, q=q)
    settings = configured(settings)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    calls = visual_mock(
        monkeypatch,
        lambda model, ids: [criterion(cid, points="1" if cid == "result" else "2") for cid in ids],
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    assert [json.loads(c.content)["model"] for c in calls] == MODELS[:2]
    grade = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grade["total"] == "3.00"
    # No uncertainty was claimed; only the deducted part is independently checked.
    payload = json.loads(json.loads(calls[1].content)["input"][0]["content"][0]["text"])
    assert [c["id"] for c in payload["approved_context"]["criteria"]] == ["result"]
    before = session.scalar(select(func.count()).select_from(ProviderCall))
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    assert len(calls) == before == 2
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == before


def test_unresolved_policy_gap_stops_at_terra_with_its_specific_reason(
    context, session, monkeypatch
):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)

    def plan(model, ids):
        result = [
            criterion(cid) if cid == "method" else criterion(cid, points=None, grading="policy_gap")
            for cid in ids
        ]
        if model == MODELS[1]:
            result[0]["reason"] = (
                "The marking scheme does not define credit for this alternative method."
            )
        return result

    calls = visual_mock(monkeypatch, plan)
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert len(calls) == 2 and grades["status"] == "REVIEW_REQUIRED"
    assert grades["total"] is None and Decimal(grades["provisional_points"]) == Decimal("2")
    score = grades["questions"][0]["criteria"][1]
    assert score["points"] is None and score["evaluation_status"] == "policy_gap"
    assert score["reason"].startswith("The marking scheme does not define")


@pytest.mark.parametrize("final_clear", [True, False])
def test_page_mapping_tries_sol_only_after_terra_is_uncertain(
    one_page, session, monkeypatch, final_clear
):
    client, doc, settings = one_page
    settings = configured(settings)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    job = start_reading(client, doc, layout_only=True).json()
    for model in MODELS:
        proposal = (
            layout()
            if model == MODELS[2] and final_clear
            else layout(warnings=["Question label partly obscured"])
        )
        dispatch(monkeypatch, session, settings, proposal, model=model)
    job = client.get(f"/api/v1/recognition-jobs/{job['id']}").json()
    assert job["policy"]["models"] == MODELS
    assert job["progress"]["completed_pages"] == 1
    assert job["provider_call_count"] == 3
    assert bool(job["progress"]["flags"]) is not final_clear
    saved = session.get(RecognitionJob, UUID(job["id"]))
    # Policy is immutable job input; changing global settings doesn't rewrite it.
    assert saved.policy["models"] == MODELS


@pytest.mark.parametrize("count", [None, 300000])
def test_failed_or_oversized_free_count_never_dispatches_paid_inference(
    context, session, monkeypatch, count
):
    client, doc, paper, assignment, settings = cascade(context, session, monkeypatch)
    requests = []

    def handler(request):
        requests.append(request.url.path)
        assert request.url.path.endswith("/responses/input_tokens")
        return (
            httpx.Response(503, json={"error": {"message": "Synthetic counter unavailable"}})
            if count is None
            else httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": count}
            )
        )

    monkeypatch.setattr(
        openai_grader,
        "build_client",
        lambda s: OpenAI(
            api_key="test-only",
            max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        ),
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    assert len(requests) == 1
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0


def test_budget_denial_stops_before_paid_call_or_sol_escalation(context, session, monkeypatch):
    client, doc, paper, assignment, settings = cascade(context, session, monkeypatch)
    calls = visual_mock(monkeypatch, lambda model, ids: [criterion(cid) for cid in ids])
    assert (
        start(client, doc, paper, assignment_id=assignment, spend_cap_usd="0.000001").status_code
        == 202
    )
    assert not calls
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0


@pytest.mark.parametrize("resolved_by", MODELS)
def test_clean_text_answers_follow_the_same_bounded_cascade(
    grader_context, monkeypatch, resolved_by
):
    from backend.app.domain.requests import TypedAnswer
    from backend.app.providers.cascaded_text_grader import CascadedTextGrader

    base, run, evidence = grader_context
    body = response_body()

    def respond(request):
        sent = json.loads(request.content)
        content = sent["input"][0]["content"]
        payload = json.loads(content)
        ids = {c["id"] for c in payload["approved_context"]["criteria"]}
        proposal = text_wire()
        proposal["criteria"] = [c for c in proposal["criteria"] if c["criterion_id"] in ids]
        for c in proposal["criteria"]:
            if c["criterion_id"] == "result" and MODELS.index(sent["model"]) < MODELS.index(
                resolved_by
            ):
                c["points"] = None
                c["rationale"] = "The partial-credit rule is unclear."
                proposal["flags"] = ["POLICY_GAP"]
        body["model"] = sent["model"]
        body["output"][0]["content"][0]["text"] = json.dumps(proposal)

    calls = mock_sdk(monkeypatch, body, on_request=respond)
    grader = CascadedTextGrader(
        engine=base.engine,
        tenant_id=base.tenant_id,
        run_id=run.id,
        run_cap=Decimal("1"),
        sources=base.sources,
        settings=configured(base.settings).model_copy(update={"openai_model": MODELS[0]}),
    )
    result = grader.grade(text_question(), TypedAnswer(question_id="Q1", text=ANSWER), evidence)
    assert sum(c.points for c in result.criteria) == Decimal(4)
    assert not result.flags
    assert [json.loads(c.content)["model"] for c in calls] == MODELS[
        : MODELS.index(resolved_by) + 1
    ]
    for call in calls[1:]:
        payload = json.loads(json.loads(call.content)["input"][0]["content"])
        assert [c["id"] for c in payload["approved_context"]["criteria"]] == ["result"]


def test_handwriting_reading_escalates_to_sol_without_confirming_text(
    one_page, session, monkeypatch
):
    client, doc, settings = one_page
    settings = configured(settings)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    job = start_reading(client, doc).json()
    dispatch(monkeypatch, session, settings, layout(), model=MODELS[0])
    uncertain = reading_wire("ambiguous", "[unclear]")
    uncertain["uncertainties"] = [{"quote": "[unclear]", "description": "Digit obscured"}]
    for model in MODELS:
        dispatch(
            monkeypatch,
            session,
            settings,
            reading_wire() if model == MODELS[2] else uncertain,
            model=model,
        )
    saved = client.get(f"/api/v1/recognition-jobs/{job['id']}").json()
    assert saved["provider_call_count"] == 4
    assert saved["progress"]["readings"][0]["tier"] == 3
    assert client.get(f"/api/v1/documents/{doc['id']}").json()["checked_readings"] == []


@pytest.mark.parametrize("terra,expected", [("1.5", MODELS[:2]), ("2", MODELS)])
def test_text_half_mark_policy_accepts_terra_or_escalates_larger_gap(
    grader_context, monkeypatch, terra, expected
):
    from backend.app.domain.requests import TypedAnswer
    from backend.app.providers.cascaded_text_grader import CascadedTextGrader

    base, run, evidence = grader_context
    body = response_body()

    def respond(request):
        sent = json.loads(request.content)
        payload = json.loads(sent["input"][0]["content"])
        ids = {c["id"] for c in payload["approved_context"]["criteria"]}
        proposal = text_wire()
        proposal["criteria"] = [c for c in proposal["criteria"] if c["criterion_id"] in ids]
        for c in proposal["criteria"]:
            if c["criterion_id"] == "result":
                c["points"] = "1" if sent["model"] == MODELS[0] else terra
        body["model"] = sent["model"]
        body["output"][0]["content"][0]["text"] = json.dumps(proposal)

    calls = mock_sdk(monkeypatch, body, on_request=respond)
    q = text_question()
    q.reference_answer += " Partial credit for correct working."
    grader = CascadedTextGrader(
        engine=base.engine,
        tenant_id=base.tenant_id,
        run_id=run.id,
        run_cap=Decimal("1"),
        sources=base.sources,
        settings=configured(base.settings).model_copy(
            update={"openai_model": MODELS[0], "grading_routing_policy": "selective-v2"}
        ),
    )
    result = grader.grade(q, TypedAnswer(question_id="Q1", text=ANSWER), evidence)
    assert [json.loads(c.content)["model"] for c in calls] == expected
    assert result.criteria[1].points == Decimal(terra)
    assert not result.flags


@pytest.mark.parametrize(
    "first,second,flag,expected_calls",
    [
        ("1", "2", None, 1),
        ("0", "2", None, 1),
        (None, "2", "UNCERTAIN", 2),
        (None, None, "UNCERTAIN", 2),
        (None, None, "POLICY_GAP", 1),
    ],
)
def test_typed_economy_uses_terra_only_for_unresolved_criteria_and_never_sol(
    grader_context, monkeypatch, first, second, flag, expected_calls
):
    from backend.app.domain.requests import TypedAnswer
    from backend.app.providers.cascaded_text_grader import CascadedTextGrader

    base, run, evidence = grader_context
    body = response_body()

    def respond(request):
        sent = json.loads(request.content)
        payload = json.loads(sent["input"][0]["content"])
        ids = {c["id"] for c in payload["approved_context"]["criteria"]}
        proposal = text_wire()
        proposal["criteria"] = [c for c in proposal["criteria"] if c["criterion_id"] in ids]
        for c in proposal["criteria"]:
            if c["criterion_id"] == "result":
                c["points"] = first if sent["model"] == MODELS[0] else second
        proposal["flags"] = (
            [flag] if flag and (sent["model"] == MODELS[0] or second is None) else []
        )
        body["model"] = sent["model"]
        body["output"][0]["content"][0]["text"] = json.dumps(proposal)

    calls = mock_sdk(monkeypatch, body, on_request=respond)
    q = text_question()
    q.reference_answer += " Partial credit for correct working."
    grader = CascadedTextGrader(
        engine=base.engine,
        tenant_id=base.tenant_id,
        run_id=run.id,
        run_cap=Decimal("1"),
        sources=base.sources,
        settings=configured(base.settings).model_copy(
            update={
                "openai_model": MODELS[0],
                "grading_routing_policy": "selective-v2",
                "typed_economy_mode": True,
            }
        ),
    )
    result = grader.grade(q, TypedAnswer(question_id="Q1", text=ANSWER), evidence)
    assert [json.loads(c.content)["model"] for c in calls] == MODELS[:expected_calls]
    if expected_calls == 2:
        target = json.loads(json.loads(calls[1].content)["input"][0]["content"])
        assert [c["id"] for c in target["approved_context"]["criteria"]] == ["result"]
    assert result.criteria[0].points == 2
    expected = first if expected_calls == 1 else second
    assert result.criteria[1].points == (Decimal(expected) if expected is not None else None)


@pytest.mark.parametrize("uncertain,expected_calls", [(False, 1), (True, 2)])
def test_typed_pdf_visual_fallback_is_also_capped_at_luna_terra(
    context, session, monkeypatch, uncertain, expected_calls
):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)
    calls = visual_mock(
        monkeypatch,
        lambda model, ids: [
            criterion(
                cid, points=None if uncertain and model == MODELS[0] and cid == "result" else "1"
            )
            for cid in ids
        ],
    )
    started = start(client, doc, paper, assignment_id=assignment, model_profile="typed-economy")
    assert started.status_code == 202, started.text
    assert [json.loads(c.content)["model"] for c in calls] == MODELS[:expected_calls]
    run = session.get(Run, UUID(started.json()["id"]))
    assert run.options["final_model"] is None
