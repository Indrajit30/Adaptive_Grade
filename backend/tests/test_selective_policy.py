"""Ordered continuation inference, instructor profiles and selective provider dispatch."""

import json
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.app.domain.grading import CriterionAssessment, CriterionScore
from backend.app.models import PaperArchive, ProviderCall, Run
from backend.app.services import workflow
from backend.app.services.grading_policy import effective_question, profile, sol_needed
from backend.app.services.ordered_mapping import apply_order
from backend.tests.test_automatic_recognition import layout
from backend.tests.test_openai_grading import question
from backend.tests.test_three_tier_cascade import MODELS, cascade, visual_mock
from backend.tests.test_transcriptions import context as context
from backend.tests.test_visual_grading import criterion, start


def continuation(**updates):
    value = layout(
        regions=[
            {
                "question_id": None,
                "bbox": [0.05, 0.05, 0.95, 0.5],
                "anchor": "(f)–(g)",
                "uncertain": True,
            }
        ],
        warnings=["The main question label is missing; association with Q4 is uncertain."],
    )
    return {**value, **updates}


def test_ordered_continuation_uses_previous_without_mutating_provider_output():
    source = continuation()
    result = apply_order(source, "Q4", ["Q1", "Q2", "Q3", "Q4", "Q5"])
    assert result["regions"][0]["question_id"] == "Q4"
    assert result["regions"][0]["mapping_basis"] == "ordered_continuation"
    assert not result["warnings"] and not result["regions"][0]["uncertain"]
    assert source["regions"][0]["question_id"] is None


@pytest.mark.parametrize(
    "previous,warnings",
    [
        (None, ["Question label is missing."]),
        ("Q4", ["Writing is unreadable; question label is missing."]),
        ("Q4", ["Multiple different questions may overlap."]),
    ],
)
def test_order_rule_does_not_guess_missing_context(previous, warnings):
    source = continuation(warnings=warnings)
    assert apply_order(source, previous, ["Q1", "Q4", "Q5"]) == source


def test_order_rule_preserves_new_heading_and_flags_reordering():
    source = continuation(
        regions=[
            {"question_id": "Q5", "bbox": [0, 0, 1, 1], "anchor": "Question 5", "uncertain": False}
        ],
        warnings=[],
    )
    assert apply_order(source, "Q4", ["Q1", "Q4", "Q5"]) == source
    source["regions"][0]["question_id"] = "Q1"
    result = apply_order(source, "Q4", ["Q1", "Q4", "Q5"])
    assert result["regions"][0]["uncertain"] and result["warnings"]


def test_effective_follow_through_reconciles_import_defaults_but_keeps_saved_question():
    q = question()
    q.reference_answer += "\nFollow-through from the student’s calculation."
    original = q.model_dump()
    effective = effective_question(q, imported=True)
    assert effective.policy.within_question_follow_through
    assert q.model_dump() == original and not q.policy.within_question_follow_through
    assert not effective_question(q, imported=False).policy.within_question_follow_through
    assert not effective_question(
        q.model_copy(update={"reference_answer": "No follow-through."}), imported=True
    ).policy.within_question_follow_through
    assert profile("normal") != profile("lenient")


@pytest.mark.parametrize(
    "points,flags,recognition,grading,expected",
    [
        ("0", [], "resolved", "resolved", False),
        ("1", ["STUDENT_WORK_CONTRADICTION"], "resolved", "resolved", False),
        ("1", ["IMAGE_OCR_CONTRADICTION"], "resolved", "resolved", False),
        (None, ["MODEL_DISAGREEMENT"], "resolved", "uncertain", True),
        (None, [], "uncertain", "resolved", True),
        (None, ["OTHER_REVIEW_REQUIRED"], "resolved", "policy_gap", False),
    ],
)
def test_sol_requires_mark_changing_or_reading_uncertainty(
    points, flags, recognition, grading, expected
):
    score = CriterionScore(
        id="c1",
        points=points,
        reason="Saved grading explanation",
        assessment=CriterionAssessment(
            flags=flags,
            recognition=recognition,
            structure="resolved",
            grading=grading,
            requires_review=bool(flags) or points is None,
        ),
    )
    assert sol_needed(score) is expected


def test_agreed_scored_contradiction_stops_before_sol(context, session, monkeypatch):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)
    calls = visual_mock(
        monkeypatch,
        lambda model, ids: [
            criterion(cid, flags=["STUDENT_WORK_CONTRADICTION"] if cid == "result" else [])
            for cid in ids
        ],
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    assert [json.loads(call.content)["model"] for call in calls] == MODELS[:2]
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["questions"][0]["criteria"][1]["points"] == "2"
    assert grades["questions"][0]["criteria"][1]["assessment"]["requires_review"]


def test_lenient_profile_is_pinned_and_sent_to_every_model(context, session, monkeypatch):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)
    calls = visual_mock(monkeypatch, lambda model, ids: [criterion(cid) for cid in ids])
    result = start(client, doc, paper, assignment_id=assignment, grading_style="lenient")
    assert result.status_code == 202, result.text
    run = session.get(Run, UUID(result.json()["id"]))
    assert run.options["grading_style"] == "lenient"
    payload = json.loads(json.loads(calls[0].content)["input"][0]["content"][0]["text"])
    assert payload["grading_profile"]["style"] == "lenient"
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["grading_style"] == "lenient"
    assert (
        start(client, doc, paper, assignment_id=assignment, grading_style="normal").status_code
        == 409
    )


def test_archive_removes_active_access_but_keeps_cost_history(context, session, monkeypatch):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)
    calls = visual_mock(monkeypatch, lambda model, ids: [criterion(cid) for cid in ids])
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    tenant = workflow.get_settings().dev_tenant_id
    before = client.get(f"/api/v1/assignments/{assignment}/costs").json()["totals"]
    item = PaperArchive(
        tenant_id=tenant,
        assignment_id=UUID(assignment),
        submission_id=UUID(paper),
        document_id=UUID(doc["id"]),
        archived_by=workflow.get_settings().dev_user_id,
        manifest_sha256="a" * 64,
    )
    session.add(item)
    session.commit()
    assert client.get(f"/api/v1/submissions/{paper}/grades").status_code == 404
    assert client.get(f"/api/v1/documents/{doc['id']}").status_code == 404
    assert client.get(f"/api/v1/assignments/{assignment}").json()["submissions"] == []
    assert client.get(f"/api/v1/assignments/{assignment}/costs").json()["totals"] == before
    with pytest.raises(IntegrityError):
        session.execute(text("DELETE FROM paper_archives"))
        session.commit()
    session.rollback()
    assert len(calls) == 1 and session.scalar(select(ProviderCall)) is not None


def test_ordered_mapping_continuation_finishes_without_terra_or_sol(context, session, monkeypatch):
    from backend.tests.test_automatic_exams import isolated_doc
    from backend.tests.test_automatic_recognition import dispatch
    from backend.tests.test_automatic_recognition import start as start_reading
    from backend.tests.test_documents import make_pdf

    client, _, settings = context
    doc, _ = isolated_doc(
        client,
        session,
        settings,
        question().model_dump(mode="json"),
        raw=make_pdf(["page", "continuation"], image_only=True),
    )
    job = start_reading(client, doc, layout_only=True, ordered_pages=True).json()
    clear = layout(
        regions=[
            {"question_id": "Q1", "bbox": [0, 0, 1, 1], "anchor": "Question 1", "uncertain": False}
        ]
    )
    calls = dispatch(monkeypatch, session, settings, clear)
    follow = continuation(warnings=["No main question label is printed on this continuation page."])
    calls += dispatch(monkeypatch, session, settings, follow)
    saved = client.get(f"/api/v1/recognition-jobs/{job['id']}").json()
    assert saved["progress"]["completed_pages"] == 2
    assert len(calls) == 2 and saved["provider_call_count"] == 2
    assert saved["progress"]["located_regions"][-1]["question_id"] == "Q1"
    assert saved["progress"]["located_regions"][-1]["mapping_basis"] == "ordered_continuation"
    sent = json.loads(calls[-1].content)
    payload = json.loads(sent["input"][0]["content"][0]["text"])
    assert payload["ordered_pages"] is True and payload["previous_question_hint"] == "Q1"


def test_two_model_profile_still_checks_partial_credit_deductions(context, session, monkeypatch):
    from backend.tests.test_three_tier_cascade import configured
    from backend.tests.test_visual_grading import prepared

    q = question().model_dump(mode="json")
    q["reference_answer"] += "\nPartial credit for a correct intermediate value."
    client, doc, paper, assignment, settings = prepared(context, session, monkeypatch, q=q)
    settings = configured(settings).model_copy(
        update={"visual_final_model": None, "visual_max_attempts": 2}
    )
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    calls = visual_mock(
        monkeypatch,
        lambda model, ids: [criterion(cid, points="1" if cid == "result" else "2") for cid in ids],
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    assert [json.loads(c.content)["model"] for c in calls] == MODELS[:2]


@pytest.mark.parametrize(
    "luna,terra,expected",
    [("0", "0.5", False), ("1", "0.5", False), ("0", "1", True), ("2", "2", False)],
)
def test_half_mark_score_gap_threshold(luna, terra, expected):
    from decimal import Decimal

    from backend.app.services.grading_policy import score_disagreement

    assert score_disagreement(Decimal(luna), Decimal(terra), "selective-v2") is expected
    assert score_disagreement(Decimal(luna), Decimal(terra), "selective-v1") is (luna != terra)


def test_half_mark_grid_preserves_stricter_rubric_and_rejects_incompatible_maximum():
    import re
    from decimal import Decimal

    from backend.app.providers.visual_grader import output_schema
    from backend.app.services.grading_policy import half_mark_question

    q = question()
    q.criteria[0].increment = Decimal("0.01")
    effective = half_mark_question(q)
    assert effective.criteria[0].increment == Decimal("0.5")
    assert q.criteria[0].increment == Decimal("0.01")
    q.criteria[0].increment = Decimal("1")
    assert half_mark_question(q).criteria[0].increment == 1
    q.criteria[0].max_points = Decimal("0.25")
    with pytest.raises(ValueError, match="half-mark"):
        half_mark_question(q)
    pattern = output_schema(True)["$defs"]["VisualCriterion"]["properties"]["points"]["anyOf"][0][
        "pattern"
    ]
    assert re.fullmatch(pattern, "2.50")
    assert not re.fullmatch(pattern, "2.25")


@pytest.mark.parametrize("terra,expected_models", [("1.5", MODELS[:2]), ("1", MODELS)])
def test_half_mark_difference_accepts_terra_but_larger_gap_reaches_sol(
    context, session, monkeypatch, terra, expected_models
):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)
    calls = visual_mock(
        monkeypatch,
        lambda model, ids: [
            criterion(
                cid,
                points="2" if model == MODELS[0] else terra,
                flags=["OTHER_REVIEW_REQUIRED"] if model == MODELS[0] and cid == "result" else [],
            )
            for cid in ids
        ],
    )
    result = start(client, doc, paper, assignment_id=assignment, routing_policy="selective-v2")
    assert result.status_code == 202, result.text
    assert [json.loads(c.content)["model"] for c in calls] == expected_models
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["questions"][0]["criteria"][1]["points"] == terra
    assert grades["routing_policy"] == "selective-v2"


def test_half_mark_policy_still_escalates_unreadable_work(context, session, monkeypatch):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)
    calls = visual_mock(
        monkeypatch,
        lambda model, ids: [
            criterion(cid, points=None, recognition="uncertain")
            if cid == "result" and model != MODELS[2]
            else criterion(cid)
            for cid in ids
        ],
    )
    assert (
        start(
            client, doc, paper, assignment_id=assignment, routing_policy="selective-v2"
        ).status_code
        == 202
    )
    assert [json.loads(c.content)["model"] for c in calls] == MODELS


def test_quarter_mark_output_is_not_rounded_or_saved(context, session, monkeypatch):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)
    calls = visual_mock(
        monkeypatch,
        lambda model, ids: [
            criterion(cid, points="1.25" if model == MODELS[0] and cid == "result" else "2")
            for cid in ids
        ],
    )
    assert (
        start(
            client, doc, paper, assignment_id=assignment, routing_policy="selective-v2"
        ).status_code
        == 202
    )
    assert [json.loads(c.content)["model"] for c in calls] == MODELS[:2]
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["questions"][0]["criteria"][1]["points"] == "2"


def test_terra_reading_uncertainty_still_reaches_sol_even_with_a_valid_luna_score(
    context, session, monkeypatch
):
    client, doc, paper, assignment, _ = cascade(context, session, monkeypatch)

    def plan(model, ids):
        return [
            criterion(cid, points=None, recognition="uncertain")
            if model == MODELS[1] and cid == "result"
            else criterion(
                cid,
                flags=["OTHER_REVIEW_REQUIRED"] if model == MODELS[0] and cid == "result" else [],
            )
            for cid in ids
        ]

    calls = visual_mock(monkeypatch, plan)
    assert (
        start(
            client, doc, paper, assignment_id=assignment, routing_policy="selective-v2"
        ).status_code
        == 202
    )
    assert [json.loads(c.content)["model"] for c in calls] == MODELS
