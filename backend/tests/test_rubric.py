from decimal import Decimal

import pytest
from pydantic import ValidationError

from backend.app.domain.grading import Evidence, GradeResult
from backend.app.domain.rubric import AnswerStatus, Rubric, validate_points


def test_synthetic_rubric_and_approval(rubric_data):
    rubric = Rubric.model_validate(rubric_data)
    rubric.require_approvable(Decimal("10"))
    assert rubric.max_points == Decimal("10.00")
    rubric.unresolved_flags.append("policy_gap")
    with pytest.raises(ValueError, match="Unresolved"):
        rubric.require_approvable(Decimal("10"))


@pytest.mark.parametrize(
    "case",
    [
        "bad_total",
        "criterion_total",
        "duplicate_question",
        "duplicate_criterion",
        "no_criteria",
        "unknown_dependency",
        "cycle",
        "policy",
        "increment",
        "negative",
        "nan",
        "extra",
        "follow_through",
        "missing_expected",
    ],
)
def test_rejects_invalid_rubrics(rubric_data, case):
    first = rubric_data["questions"][0]
    if case == "bad_total":
        rubric_data["max_points"] = "11"
    elif case == "criterion_total":
        first["criteria"][0]["max_points"] = "1"
    elif case == "duplicate_question":
        rubric_data["questions"][1]["id"] = "Q1"
    elif case == "duplicate_criterion":
        rubric_data["questions"][2]["criteria"][1]["id"] = "concept"
    elif case == "no_criteria":
        first["criteria"] = []
    elif case == "unknown_dependency":
        first["depends_on"] = ["Q99"]
    elif case == "cycle":
        first["depends_on"] = ["Q2"]
        rubric_data["questions"][1]["depends_on"] = ["Q1"]
    elif case == "policy":
        first["source_requirements"] = {"require_units": True}
    elif case == "increment":
        first["criteria"][0]["increment"] = "1.5"
    elif case == "negative":
        first["max_points"] = "-2"
    elif case == "nan":
        rubric_data["max_points"] = "NaN"
    elif case == "extra":
        rubric_data["auto_approve"] = True
    elif case == "follow_through":
        first["policy"] = {"follow_through": True}
    elif case == "missing_expected":
        first.pop("expected")
    with pytest.raises(ValidationError):
        Rubric.model_validate(rubric_data)


def test_assignment_mismatch_and_acyclic_graph(rubric_data):
    rubric_data["questions"][2]["depends_on"] = ["Q2"]
    rubric_data["questions"][2]["policy"] = {"follow_through": True}
    rubric = Rubric.model_validate(rubric_data)
    with pytest.raises(ValueError, match="does not match"):
        rubric.require_approvable(Decimal("100"))


@pytest.mark.parametrize("points", ["-0.5", "4", "0.25", "NaN"])
def test_invalid_scores(rubric_data, points):
    criterion = Rubric.model_validate(rubric_data).questions[1].criteria[0]
    with pytest.raises(ValueError):
        validate_points(Decimal(points), criterion, AnswerStatus.ANSWERED)


@pytest.mark.parametrize(
    "status", [AnswerStatus.MISSING, AnswerStatus.AMBIGUOUS, AnswerStatus.ILLEGIBLE]
)
def test_unresolved_is_not_zero(rubric_data, status):
    criterion = Rubric.model_validate(rubric_data).questions[0].criteria[0]
    validate_points(None, criterion, status)
    with pytest.raises(ValueError, match="null"):
        validate_points(Decimal(0), criterion, status)


def test_blank_and_allowed_partial_credit(rubric_data):
    criterion = Rubric.model_validate(rubric_data).questions[1].criteria[0]
    validate_points(Decimal("2.5"), criterion, AnswerStatus.ANSWERED)
    validate_points(Decimal(0), criterion, AnswerStatus.BLANK)
    with pytest.raises(ValueError, match="blank"):
        validate_points(Decimal(1), criterion, AnswerStatus.BLANK)


def test_grade_contract_evidence_and_ids(rubric_data):
    question = Rubric.model_validate(rubric_data).questions[0]
    result = GradeResult.model_validate(
        {
            "question_id": "Q1",
            "answer_status": "answered",
            "criteria": [
                {
                    "id": "choice",
                    "points": "2",
                    "reason": "Correct choice",
                    "evidence": [
                        {"file_id": "file-a", "sha256": "a" * 64, "page": 1, "bbox": [0, 0, 1, 1]}
                    ],
                }
            ],
        }
    )
    result.validate_against(question, {"file-a": "a" * 64})
    with pytest.raises(ValueError, match="this submission"):
        result.validate_against(question, {"other-file": "a" * 64})
    result.criteria[0].evidence = []
    with pytest.raises(ValueError, match="evidence"):
        result.validate_against(question, {})
    result.criteria[0].id = "invented"
    with pytest.raises(ValueError, match="criterion IDs"):
        result.validate_against(question, {})


@pytest.mark.parametrize("box", [[0, 0, 1.1, 1], [0.8, 0, 0.2, 1], [0, 0, 0, 1]])
def test_original_coordinates_reject_invalid_region(box):
    with pytest.raises(ValidationError):
        Evidence(file_id="a", sha256="a" * 64, page=1, bbox=box)
