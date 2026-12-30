import os
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.domain.grading import CriterionScore, Evidence, GradeResult
from backend.app.domain.math_expression import MathExpressionError, parse
from backend.app.domain.requests import TypedAnswer
from backend.app.domain.rubric import MathCheck, Question, Rubric
from backend.app.graders.math_verifier import AnswerContext, cross_check, verify
from backend.app.main import app
from backend.app.models import Attempt
from backend.app.seed import seed
from backend.app.services import workflow
from backend.tests.test_openai_grading import live_settings, mock_sdk, response_body
from backend.tests.test_rubric_imports import new_assignment


def formula(mode="calculation", label="SE"):
    return {
        "mode": mode,
        "answer_label": label,
        "expressions": ["s/sqrt(n)"],
        "inputs": [{"name": "s", "value": "4"}, {"name": "n", "value": "16"}],
    }


def math_question():
    return Question.model_validate(
        {
            "id": "Q1",
            "type": "math",
            "prompt": "Find SE for SD4,n16.",
            "reference_answer": "SE=4/sqrt(16)=1",
            "max_points": "4",
            "criteria": [
                {
                    "id": "method",
                    "description": "Approved expression form",
                    "max_points": "2",
                    "math_check": formula("method"),
                },
                {
                    "id": "result",
                    "description": "Correct final value",
                    "max_points": "2",
                    "math_check": {"mode": "value", "answer_label": "SE", "expected_value": "1"},
                },
            ],
        }
    )


def context(text, status="answered", flags=None):
    evidence = Evidence(
        file_id="file",
        sha256="a" * 64,
        page=3,
        bbox=(0.1, 0.2, 0.8, 0.4),
        excerpt=text,
        text_start=10,
        text_end=10 + len(text),
    )
    return AnswerContext(text=text, status=status, evidence=[evidence], flags=flags or [])


def grade(question, text, earlier=None, status="answered", flags=None):
    return verify(
        question,
        TypedAnswer(question_id=question.id, text=text, status=status),
        {question.id: context(text, status, flags), **(earlier or {})},
    )


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("4/sqrt(16)", "1"),
        ("4/√16", "1"),
        ("-2^2", "-4"),
        ("(-2)**2", "4"),
        ("2^3^2", "512"),
        ("mean(1,2,3)", "2"),
        ("variance_s(1,2,3)", "1"),
        ("variance_p(1,2,3)", "0.6666666666666666666666666667"),
        ("stdev_s(1,2,3)", "1"),
        ("sem(1,2,3)", "0.5773502691896257645091487805"),
        ("abs(-2)+sum(1,2)", "5"),
    ],
)
def test_bounded_decimal_arithmetic_and_statistics(expression, expected):
    assert abs(parse(expression).calculate({}) - Decimal(expected)) < Decimal("1e-26")


@pytest.mark.parametrize(
    "expression",
    [
        '__import__("os")',
        'open("file")',
        "x.y",
        "[1,2]",
        "lambda:1",
        "1;2",
        "2**999999",
        "2**0.5",
        "sqrt(-1)",
        "1/0",
        "0e99999",
        "1e1000",
        "n+1",
        "(" * 18 + "1" + ")" * 18,
        "1+" * 300 + "1",
    ],
)
def test_unsupported_unbounded_or_code_like_inputs_are_not_executed(expression):
    with pytest.raises((MathExpressionError, ValueError)):
        parse(expression).calculate({})


def test_partial_credit_separates_method_from_wrong_final_number():
    result = grade(math_question(), "SE = 4/sqrt(16) = 2")
    assert [score.points for score in result.criteria] == [Decimal(2), Decimal(0)]
    assert [r.outcome for r in result.math_verification] == ["pass", "fail"]
    assert "MATH_GRADE_REVIEW_REQUIRED" in result.flags
    ref = result.criteria[0].evidence[0]
    assert ref.excerpt == "SE = 4/sqrt(16) = 2" and ref.text_start == 10
    result.validate_against(math_question(), {"file": "a" * 64})


def test_calculation_chain_catches_bad_intermediate_even_when_final_number_is_correct():
    q = math_question()
    q.criteria[0].math_check = MathCheck.model_validate(formula())
    result = grade(q, "SE = 4/sqrt(16) = 7 = 1")
    assert result.criteria[0].points == 0 and result.criteria[1].points == 2


def test_unsupported_alternative_is_reviewed_and_explicit_alternative_is_accepted():
    q = math_question()
    assert grade(q, "SE = sqrt(16)/4 = 1").criteria[0].points is None
    q.criteria[0].math_check.expressions.append("sqrt(n)/s")
    assert grade(q, "SE = sqrt(16)/4 = 1").criteria[0].points == 2


@pytest.mark.parametrize(
    "text", ["SE=1\nSE=2", "The result might be one", "SE = ?", "SE = 1-2", "SE = 1; SE = 1"]
)
def test_ambiguous_or_unsupported_fields_remain_null(text):
    result = grade(math_question(), text)
    assert all(score.points is None for score in result.criteria)


@pytest.mark.parametrize("status", ["missing", "ambiguous", "illegible", "crossed_out"])
def test_unresolved_answers_are_not_zero(status):
    result = grade(math_question(), "" if status == "missing" else "SE = 1", status=status)
    assert all(score.points is None for score in result.criteria)


def test_explicit_blank_has_zero_but_still_requires_review():
    assert [s.points for s in grade(math_question(), "", status="blank").criteria] == [0, 0]


def test_units_tolerance_and_case_are_explicit():
    q = math_question()
    q.criteria = q.criteria[1:]
    q.max_points = Decimal(2)
    q.criteria[0].math_check = MathCheck.model_validate(
        {
            "mode": "value",
            "answer_label": "SE",
            "expected_value": "100",
            "abs_tol": "0.5",
            "rel_tol": "0.01",
            "units": "m",
        }
    )
    assert grade(q, "SE = 101 m").criteria[0].points == 2
    assert grade(q, "SE = 101.01 m").criteria[0].points == 0
    assert grade(q, "SE = 100 M").criteria[0].points is None
    assert grade(q, "SE = 100").criteria[0].points == 0
    assert grade(q, "se = 100 m").criteria[0].points is None


def test_inexact_calculations_require_an_approved_tolerance():
    q = math_question()
    q.criteria = q.criteria[1:]
    q.max_points = Decimal(2)
    q.criteria[0].math_check = MathCheck.model_validate(
        {"mode": "value", "answer_label": "SE", "expressions": ["sqrt(2)"]}
    )
    assert grade(q, "SE = 1.414").criteria[0].points is None
    q.criteria[0].math_check.abs_tol = Decimal(".001")
    assert grade(q, "SE = 1.414").criteria[0].points == 2
    q.criteria[0].math_check.abs_tol = Decimal("1e-50")
    assert grade(q, "SE = 1.414").criteria[0].points == 0


def dependent():
    return Question.model_validate(
        {
            "id": "Q2",
            "type": "math",
            "max_points": "2",
            "depends_on": ["Q1"],
            "policy": {"follow_through": True},
            "criteria": [
                {
                    "id": "carried",
                    "description": "Carry earlier mean into total",
                    "max_points": "2",
                    "math_check": {
                        "mode": "calculation",
                        "answer_label": "total",
                        "expressions": ["3*m"],
                        "inputs": [
                            {
                                "name": "m",
                                "value": "10",
                                "question_id": "Q1",
                                "answer_label": "mean",
                            }
                        ],
                    },
                }
            ],
        }
    )


def test_follow_through_accepts_consistent_wrong_prior_value_with_exact_evidence():
    result = grade(dependent(), "total = 3*12 = 36", {"Q1": context("mean = 12")})
    assert result.criteria[0].points == 2
    report = result.math_verification[0]
    assert report.route == "follow_through" and report.expected == "36"
    assert (
        report.inputs[0].question_id == "Q1" and report.inputs[0].evidence[0].excerpt == "mean = 12"
    )
    assert "FOLLOW_THROUGH_REVIEW_REQUIRED" in result.flags
    result.validate_against(dependent(), {"file": "a" * 64})


def test_correct_reference_route_remains_valid_after_an_earlier_wrong_answer():
    result = grade(dependent(), "total = 3*10 = 30", {"Q1": context("mean = 12")})
    assert result.criteria[0].points == 2 and result.math_verification[0].route == "reference"
    result = grade(dependent(), "total = 3*10 = 30")
    assert result.criteria[0].points == 2


@pytest.mark.parametrize(
    "prior",
    [
        None,
        context("mean = 12", status="illegible"),
        context("mean = 12\nmean = 14"),
        context("mean = 12", flags=["SOURCE_OVERLAP"]),
        context("mean = 12 kg"),
    ],
)
def test_uncertain_upstream_values_are_not_guessed(prior):
    assert (
        grade(dependent(), "total = 3*12 = 36", {"Q1": prior} if prior else {}).criteria[0].points
        is None
    )


def test_known_carried_calculation_error_fails_its_criterion():
    q = dependent()
    # A clear wrong chain using the official route can be rejected without method guessing.
    assert grade(q, "total = 3*10 = 31", {"Q1": context("mean = 12")}).criteria[0].points == 0


def test_conflicting_or_duplicate_symbolic_declarations_need_review():
    q = math_question()
    q.criteria[0].math_check = MathCheck.model_validate(formula())
    assert grade(q, "n = 25\nSE = s/sqrt(n) = 1").criteria[0].points is None
    assert grade(q, "n = 16\nn = 25\nSE = s/sqrt(n) = 1").criteria[0].points is None


def test_source_mapping_flags_block_checks_but_confirmed_transcription_review_allows_them():
    assert all(
        s.points is None
        for s in grade(math_question(), "SE = 1", flags=["SOURCE_PAGE_REVIEW_REQUIRED"]).criteria
    )
    assert (
        grade(math_question(), "SE = 4/sqrt(16) = 1", flags=["TRANSCRIPTION_GRADE_REVIEW_REQUIRED"])
        .criteria[1]
        .points
        == 2
    )


def test_model_conflict_becomes_null_and_original_proposal_is_retained():
    q = math_question()
    local = grade(q, "SE = 4/sqrt(16) = 2")
    original = GradeResult(
        question_id="Q1",
        answer_status="answered",
        criteria=[
            CriterionScore(
                id=c.id,
                points=c.max_points,
                reason="Model proposal",
                evidence=context("SE = 4/sqrt(16) = 2").evidence,
            )
            for c in q.criteria
        ],
    )
    result = cross_check(original, local, q)
    assert result.criteria[0].points == 2 and result.criteria[1].points is None
    assert result.provider_proposal[1].points == 2 and original.criteria[1].points == 2
    assert "MATH_PROVIDER_CONFLICT" in result.flags


@pytest.mark.parametrize(
    "mutation",
    [
        lambda q: q["criteria"][0]["math_check"].update(expressions=["os.system(1)"]),
        lambda q: q["criteria"][0]["math_check"].update(inputs=[{"name": "x", "value": "4"}]),
        lambda q: q["criteria"][0]["math_check"].update(expressions=["1/0"], inputs=[]),
        lambda q: q.update(policy={"follow_through": True}, depends_on=["Q2"]),
        lambda q: q.update(policy={"require_units": True}),
    ],
)
def test_invalid_approved_math_rules_are_rejected(mutation):
    raw = math_question().model_dump(mode="json")
    mutation(raw)
    with pytest.raises(ValueError):
        Question.model_validate(raw)


def test_followthrough_reference_conflict_cycles_and_non_numeric_dependencies_rejected():
    first = {
        "id": "Q1",
        "type": "numeric",
        "max_points": "1",
        "expected": {"value": "11"},
        "criteria": [{"id": "c", "description": "Value", "max_points": "1"}],
    }
    second = dependent().model_dump(mode="json")
    second["criteria"][0]["math_check"]["inputs"][0]["answer_label"] = None
    with pytest.raises(ValueError, match="conflicts"):
        Rubric.model_validate({"max_points": "3", "questions": [first, second]})
    first["type"] = "text"
    first.pop("expected")
    with pytest.raises(ValueError, match="numeric/math"):
        Rubric.model_validate({"max_points": "3", "questions": [first, second]})


@pytest.fixture
def math_client(session, monkeypatch, tmp_path):
    settings = get_settings().model_copy(update={"storage_root": tmp_path / "storage"})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    seed(session)
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def setup(client):
    assignment = new_assignment(client, maximum="6")
    q1 = math_question().model_dump(mode="json")
    q1["criteria"][0]["math_check"] = formula("method", "mean")
    q1["criteria"][1]["math_check"] = {
        "mode": "value",
        "answer_label": "mean",
        "expected_value": "10",
    }
    q2 = dependent().model_dump(mode="json")
    version = client.post(
        f"/api/v1/assignments/{assignment}/rubrics", json={"max_points": "6", "questions": [q1, q2]}
    )
    assert version.status_code == 201, version.text
    rubric = version.json()
    assert (
        client.post(
            f"/api/v1/rubrics/{rubric['id']}/approve",
            json={"expected_revision": rubric["revision"]},
        ).status_code
        == 200
    )

    def submission(suffix, first="mean = 12", second="total = 3*12 = 36"):
        result = client.post(
            f"/api/v1/assignments/{assignment}/submissions",
            json={
                "pseudonym": "math-" + suffix,
                "idempotency_key": suffix,
                "answers": [
                    {"question_id": "Q1", "text": first},
                    {"question_id": "Q2", "text": second},
                ],
            },
        )
        assert result.status_code == 201, result.text
        return result.json()["id"]

    return assignment, rubric, submission


def test_workflow_uses_same_submission_inputs_pins_rules_and_keeps_all_checks_in_review(
    math_client, session
):
    client = math_client
    assignment, rubric, add = setup(client)
    first, second = add("a"), add("b", first="mean = 15")
    payload = {
        "rubric_version_id": rubric["id"],
        "submission_ids": [first, second],
        "idempotency_key": "local-math",
        "spend_cap_usd": "1",
    }
    path = f"/api/v1/assignments/{assignment}/runs"
    response = client.post(path, json=payload)
    assert response.status_code == 202, response.text
    assert client.post(path, json=payload).json()["id"] == response.json()["id"]
    a = client.get(f"/api/v1/submissions/{first}/grades").json()
    b = client.get(f"/api/v1/submissions/{second}/grades").json()
    qa = next(q for q in a["questions"] if q["question_id"] == "Q2")
    qb = next(q for q in b["questions"] if q["question_id"] == "Q2")
    assert qa["points"] == "2.00" and qb["points"] is None
    assert a["status"] == b["status"] == "REVIEW_REQUIRED"
    report = qa["attempts"][0]["result"]["math_verification"][0]
    assert report["route"] == "follow_through" and report["inputs"][0]["value"] == "12"
    attempts = list(session.scalars(select(Attempt).where(Attempt.submission_id == UUID(first))))
    assert all(
        row.provider == "math-verifier" and row.model == "decimal-math-v1" for row in attempts
    )
    with pytest.raises(ValueError, match="append-only"):
        attempts[0].result = {"changed": True}
        session.flush()
    session.rollback()


def test_mocked_provider_is_crosschecked_only_when_uncovered_criteria_need_it(
    math_client, monkeypatch, tmp_path
):
    client = math_client
    settings = live_settings(tmp_path)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    assignment = new_assignment(client)
    q = math_question().model_dump(mode="json")
    q["criteria"][0]["math_check"] = None
    rubric = client.post(
        f"/api/v1/assignments/{assignment}/rubrics", json={"max_points": "4", "questions": [q]}
    ).json()
    client.post(
        f"/api/v1/rubrics/{rubric['id']}/approve", json={"expected_revision": rubric["revision"]}
    )
    submission = client.post(
        f"/api/v1/assignments/{assignment}/submissions",
        json={
            "pseudonym": "mock-math",
            "idempotency_key": "answer",
            "answers": [{"question_id": "Q1", "text": "SE = 4/sqrt(16) = 2"}],
        },
    ).json()
    wire = {
        "question_id": "Q1",
        "flags": [],
        "criteria": [
            {
                "criterion_id": name,
                "points": "2",
                "rationale": "Model proposal",
                "citations": [{"source_id": "s0", "quote": "SE = 4/sqrt(16) = 2"}],
            }
            for name in ["method", "result"]
        ],
    }
    calls = mock_sdk(monkeypatch, response_body(wire))
    result = client.post(
        f"/api/v1/assignments/{assignment}/runs",
        json={
            "rubric_version_id": rubric["id"],
            "submission_ids": [submission["id"]],
            "idempotency_key": "mock-check",
            "spend_cap_usd": "1",
            "provider": "openai",
            "allow_live": True,
            "content_authorized": True,
        },
    )
    assert result.status_code == 202, result.text
    assert len(calls) == 1
    grades = client.get(f"/api/v1/submissions/{submission['id']}/grades").json()
    scores = grades["questions"][0]["criteria"]
    assert Decimal(scores[0]["points"]) == 2 and scores[1]["points"] is None
    attempt = grades["questions"][0]["attempts"][0]
    assert (
        attempt["provider"] == "openai+math"
        and Decimal(attempt["result"]["provider_proposal"][1]["points"]) == 2
    )


def test_postgres_math_checks_and_followthrough(monkeypatch, tmp_path):
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("Disposable PostgreSQL not configured")
    from sqlalchemy import create_engine

    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    monkeypatch.setattr(
        workflow,
        "get_settings",
        lambda: get_settings().model_copy(update={"storage_root": tmp_path / "storage"}),
    )
    try:
        with Session(engine) as session:
            seed(session)
            app.dependency_overrides[get_session] = lambda: session
            with TestClient(app) as client:
                assignment, rubric, add = setup(client)
                identifier = add(str(uuid4()))
                result = client.post(
                    f"/api/v1/assignments/{assignment}/runs",
                    json={
                        "rubric_version_id": rubric["id"],
                        "submission_ids": [identifier],
                        "idempotency_key": str(uuid4()),
                        "spend_cap_usd": "1",
                    },
                )
                assert result.status_code == 202, result.text
                grades = client.get(f"/api/v1/submissions/{identifier}/grades").json()
                assert (
                    next(q for q in grades["questions"] if q["question_id"] == "Q2")["points"]
                    == "2.00"
                )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_unlabelled_formula_conflict_and_invalid_followthrough_reference_are_rejected():
    with pytest.raises(ValueError, match="conflicts"):
        Question.model_validate(
            {
                "id": "Q1",
                "type": "numeric",
                "max_points": "1",
                "expected": {"value": "1"},
                "criteria": [
                    {
                        "id": "c",
                        "description": "Result",
                        "max_points": "1",
                        "math_check": {"mode": "value", "expressions": ["2"]},
                    }
                ],
            }
        )
    raw = dependent().model_dump(mode="json")
    raw["criteria"][0]["math_check"]["expressions"] = ["1/(m-10)"]
    with pytest.raises(ValueError):
        Question.model_validate(raw)


def test_radical_scope_is_explicit_and_unicode_minus_keeps_original_evidence():
    assert parse("√(16)^2").calculate({}) == 16
    with pytest.raises(MathExpressionError):
        parse("√16/4")
    with pytest.raises(MathExpressionError):
        parse("√(-2)^2").calculate({})
    q = math_question()
    q.criteria[1].math_check.expected_value = Decimal(-2)
    result = grade(q, "SE = −2")
    assert result.criteria[1].points == 2 and result.criteria[1].evidence[0].excerpt == "SE = −2"


def test_duplicate_quote_inside_a_note_cannot_receive_a_false_source_offset():
    text = "Note: SE = 1\nSE = 1"
    result = grade(math_question(), text)
    assert all(score.points is None for score in result.criteria)
    assert all(report.outcome == "review" for report in result.math_verification)


def test_resolved_labeled_field_can_be_carried_without_blocking_another_unreadable_part():
    from backend.app.graders.math_verifier import carried_inputs

    evidence = Evidence(file_id="source", sha256="a" * 64, page=1, excerpt="0.4750")
    source = AnswerContext(
        text="another part is [unclear]",
        status="ambiguous",
        evidence=[evidence],
        flags=["HANDWRITING_NEEDS_REVIEW"],
        resolved_fields={"pval": ("0.4750", [evidence])},
    )
    check = MathCheck(
        mode="value",
        expressions=["p"],
        inputs=[{"name": "p", "value": "0.0475", "question_id": "Q1", "answer_label": "pval"}],
    )
    values, proof = carried_inputs(check, {"Q1": source})
    assert values["p"] == Decimal("0.4750") and proof[0].evidence[0].excerpt == "0.4750"
    source.blocked_fields.add("pval")
    with pytest.raises(ValueError, match="unresolved"):
        carried_inputs(check, {"Q1": source})
