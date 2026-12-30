from decimal import Decimal

import pytest

from backend.app.evaluation import compare, metrics, plan


def test_ablation_plan_keeps_model_rubric_and_policy_fixed_without_claiming_a_default():
    result = plan(model="same-model", rubric_hash="same-rubric", policy_hash="same-policy")
    assert len(result["experiments"]) == 5 and not result["default_selected"]
    assert {r["model"] for r in result["experiments"]} == {"same-model"}
    assert result["experiments"][1]["image_scope"] == "full_page"
    assert result["experiments"][4]["max_visual_attempts"] == 2


def test_metrics_keep_missing_predictions_in_coverage_and_do_not_finalize_partial_totals():
    gold = [
        {"id": "a", "points": "2", "maximum": "2", "human_verified": True, "transcription": "2.18"},
        {"id": "b", "points": "1", "maximum": "2", "human_verified": True},
    ]
    predicted = [{"id": "a", "points": "2", "requires_review": False, "transcription": "2.78"}]
    result = metrics(gold, predicted)
    assert result["grading_coverage"] == 0.5 and result["complete_exam_score_error"] is None
    assert result["recognition_character_error_rate"] == 0.25
    assert result["incorrect_automatic_acceptance_rate"] == 0
    result = metrics(gold, [{"id": "a", "points": "0", "requires_review": False}])
    assert result["incorrect_automatic_acceptance_rate"] == 1
    assert Decimal(result["mean_absolute_error_on_scored"]) == 2


def test_unverified_chatgpt_scores_are_not_gold_and_mock_results_cannot_select_default():
    with pytest.raises(ValueError, match="human verification"):
        metrics([{"id": "a", "points": "2", "maximum": "2"}], [])
    output = compare(
        [{"id": "a", "points": "2", "maximum": "2", "human_verified": True}],
        [
            {
                "id": "D",
                "source_kind": "mock",
                "predictions": [{"id": "a", "points": "2", "requires_review": False}],
            }
        ],
    )
    assert not output["live_benchmark"] and not output["default_selected"]
