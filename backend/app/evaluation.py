"""Controlled ablation plans and honest metrics; reporting never invokes a provider."""

import argparse
import json
from decimal import Decimal
from pathlib import Path

STRATEGIES = {
    "A": {"grading_strategy": "text_only", "image_scope": "crop", "max_visual_attempts": 1},
    "B": {
        "grading_strategy": "direct_visual",
        "image_scope": "full_page",
        "max_visual_attempts": 1,
    },
    "C": {"grading_strategy": "direct_visual", "image_scope": "crop", "max_visual_attempts": 1},
    "D": {
        "grading_strategy": "ocr_assisted_visual",
        "image_scope": "crop",
        "max_visual_attempts": 1,
    },
    "E": {
        "grading_strategy": "ocr_assisted_visual",
        "image_scope": "crop",
        "max_visual_attempts": 2,
    },
}


def plan(*, model, rubric_hash, policy_hash):
    return {
        "experiments": [
            {
                "id": key,
                "model": model,
                "grading_model": model,
                "rubric_hash": rubric_hash,
                "policy_hash": policy_hash,
                **values,
            }
            for key, values in STRATEGIES.items()
        ],
        "default_selected": False,
        "required_comparison_controls": [
            "same original source",
            "same approved rubric",
            "same primary model",
            "same strictness",
            "same human gold labels",
        ],
        "limitations": [
            "A plan is not a benchmark result",
            "Model agreement is not ground truth",
            "No provider calls are made by this reporting command",
        ],
    }


def distance(a, b):
    if len(a) > 4096 or len(b) > 4096:
        raise ValueError("Recognition metric input exceeds the bounded length")
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def metrics(gold, predictions):
    """Gold is explicitly adjudicated criterion data; missing predictions stay in coverage."""
    if any(not row.get("human_verified", False) for row in gold):
        raise ValueError("Evaluation gold requires explicit human verification")
    known = {row["id"]: row for row in gold}
    if len(known) != len(gold):
        raise ValueError("Duplicate gold criterion IDs")
    predicted = {row["id"]: row for row in predictions}
    if len(predicted) != len(predictions) or not set(predicted) <= set(known):
        raise ValueError("Duplicate or unknown prediction IDs")
    scored = []
    automatic = []
    errors = []
    wrong_accepted = 0
    incorrect = 0
    for cid, row in known.items():
        item = predicted.get(cid, {})
        points = item.get("points")
        if points is None:
            continue
        value, truth = Decimal(str(points)), Decimal(str(row["points"]))
        if not value.is_finite() or not Decimal(0) <= value <= Decimal(str(row["maximum"])):
            raise ValueError("Prediction exceeds criterion bounds")
        scored.append(cid)
        errors.append(abs(value - truth))
        incorrect += value != truth
        if not item.get("requires_review", True):
            automatic.append(cid)
            wrong_accepted += value != truth
    count = len(known)
    complete = len(scored) == count and count > 0
    result = {
        "criteria": count,
        "scored_criteria": len(scored),
        "unresolved_criteria": count - len(scored),
        "grading_coverage": len(scored) / count if count else None,
        "automatic_coverage": len(automatic) / count if count else None,
        "exact_criterion_agreement_on_scored": (len(scored) - incorrect) / len(scored)
        if scored
        else None,
        "mean_absolute_error_on_scored": str(sum(errors, Decimal(0)) / len(errors))
        if errors
        else None,
        "incorrect_automatic_acceptance_rate": wrong_accepted / len(automatic)
        if automatic
        else None,
        "complete_exam_score_error": str(
            abs(
                sum((Decimal(str(predicted[cid]["points"])) for cid in known), Decimal(0))
                - sum((Decimal(str(r["points"])) for r in gold), Decimal(0))
            )
        )
        if complete
        else None,
        "incomplete_total_not_a_final_score": not complete,
        "recognition_character_error_rate": None,
        "recognition_word_error_rate": None,
    }
    text_rows = [
        (r["transcription"], predicted[cid].get("transcription", ""))
        for cid, r in known.items()
        if "transcription" in r and cid in predicted
    ]
    chars = sum(len(a) for a, _ in text_rows)
    words = sum(len(a.split()) for a, _ in text_rows)
    if chars:
        result["recognition_character_error_rate"] = (
            sum(distance(a, b) for a, b in text_rows) / chars
        )
    if words:
        result["recognition_word_error_rate"] = (
            sum(distance(a.split(), b.split()) for a, b in text_rows) / words
        )
    return result


def compare(gold, experiments):
    rows = []
    for experiment in experiments:
        result = metrics(gold, experiment["predictions"])
        rows.append(
            {
                "id": experiment["id"],
                **result,
                "cost_basis": experiment.get("cost_basis", "not_measured"),
                "cost_usd": experiment.get("cost_usd"),
                "elapsed_seconds": experiment.get("elapsed_seconds"),
                "source_kind": experiment.get("source_kind", "unspecified"),
            }
        )
    measured = all(
        r["source_kind"] == "human_labeled_real_exam"
        and r["cost_basis"] == "reported_usage_estimate"
        for r in rows
    )
    return {
        "experiments": rows,
        "live_benchmark": measured,
        "default_selected": False,
        "note": "Coverage and error must be considered together. "
        "Mock outcomes do not establish recognition or grading accuracy.",
    }


def main():
    parser = argparse.ArgumentParser(
        description="Plan or report grading ablations without provider calls"
    )
    parser.add_argument("--gold", type=Path)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--model", default="configured_primary_model")
    parser.add_argument("--rubric-hash", default="approved_rubric_hash_required")
    parser.add_argument("--policy-hash", default="approved_policy_hash_required")
    args = parser.parse_args()
    if args.gold and args.predictions:
        output = compare(
            json.loads(args.gold.read_text()), json.loads(args.predictions.read_text())
        )
    elif args.gold or args.predictions:
        parser.error("Provide both human-verified gold and predictions")
    else:
        output = plan(model=args.model, rubric_hash=args.rubric_hash, policy_hash=args.policy_hash)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
