"""Explicit instructor profiles and cost-aware escalation, without changing saved rubrics."""

import re
from decimal import Decimal
from math import lcm

VERSION = "selective-v1"
PROFILES = {
    "normal": (
        "NORMAL: Apply the stated rubric, maxima, increments and explicit partial-credit "
        "allowances. "
        "For an unlisted incorrect response, award only credit supported by an identifiable rubric "
        "component; otherwise zero. A missing special-case allowance alone is not a policy gap. "
        "Accept equivalent correct wording/methods. Apply follow-through only in the subparts "
        "where "
        "the source explicitly grants it. A student's contradiction is an error to score under the "
        "rubric, not automatically an uncertain reading or scoring-policy gap."
    ),
    "lenient": (
        "LENIENT (instructor-authorized): Award proportionate partial credit for demonstrably "
        "relevant "
        "understanding or a sensible method even if the rubric does not list that exact mistake. "
        "Credit correct hypotheses structure, valid setup, useful intermediate steps and a sound "
        "method despite arithmetic or nonessential notation errors. For mostly correct method with "
        "a local slip, consider roughly half to three-quarters of the criterion maximum; for a "
        "limited correct component, a smaller justified fraction. Use only allowed increments. "
        "Do not award full marks when an essential result or concept is wrong. Do not "
        "double-penalize "
        "a carried arithmetic error when subsequent reasoning is sound. Wrong MCQ selections "
        "alone, "
        "blank, unrelated or nonsensical answers earn zero. Never invent missing work or resolve "
        "unreadable writing in the student's favor; unreadable work remains null. Explain the "
        "specific visible work supporting every partial mark."
    ),
}


def profile(style, routing_policy="selective-v1"):
    instructions = PROFILES[style]
    if routing_policy == "selective-v2":
        instructions += (
            " Award only multiples of 0.5 marks, respecting any stricter criterion increment. "
            "Never award quarter marks or round an unsupported score. For lenient partial credit, "
            "use identifiable correct components: about half credit for a relevant but incomplete "
            "method, most credit for a sound method with a local slip, and full credit only for "
            "an essentially correct response. Select the supported allowed half-mark band and "
            "explain the credited component; uncertainty about reading remains null."
        )
    return {"style": style, "version": routing_policy, "instructions": instructions}


def score_disagreement(first, second, routing_policy):
    if first is None or second is None:
        return False
    threshold = Decimal("0.5") if routing_policy == "selective-v2" else Decimal(0)
    return abs(first - second) > threshold


def half_mark_question(question):
    criteria = []
    for criterion in question.criteria:
        step = Decimal(lcm(int(criterion.increment * 100), 50)) / 100
        if criterion.max_points % step:
            raise ValueError("Criterion maximum must support half-mark scoring: " + criterion.id)
        criteria.append(criterion.model_copy(update={"increment": step}))
    return question.model_copy(update={"criteria": criteria})


def effective_question(question, *, imported=False, style="normal"):
    """Imported false defaults must not negate explicit written follow-through allowances."""
    reference = question.reference_answer or ""
    positive = re.search(r"follow[\s‐‑–-]*through", reference, re.I)
    negative = re.search(
        r"(?:no|without|disallow|disable)\s+follow[\s‐‑–-]*through", reference, re.I
    )
    if (
        style == "lenient"
        and question.type in {"text", "math"}
        and not any(c.math_check for c in question.criteria)
    ):
        return question.model_copy(
            update={
                "policy": question.policy.model_copy(
                    update={"within_question_follow_through": True}
                )
            }
        )
    if imported and positive and not negative and not any(c.math_check for c in question.criteria):
        return question.model_copy(
            update={
                "policy": question.policy.model_copy(
                    update={"within_question_follow_through": True}
                )
            }
        )
    return question


def sol_needed(score):
    assessment = score.assessment
    if assessment and assessment.grading == "policy_gap":
        return False  # An instructor rule is required; another model cannot authorize it.
    if assessment and "MODEL_DISAGREEMENT" in assessment.flags:
        return True
    if assessment and (assessment.recognition != "resolved" or assessment.structure != "resolved"):
        return True
    if score.points is None:
        return True
    # Resolved student contradictions/OCR discrepancies keep their explanation/review flag.
    # They do not spend another call merely to repeat the same awarded marks.
    return bool(assessment and assessment.grading not in {"resolved", "policy_gap"})


def model_profile(requested, strategy, routing_policy=None):
    if requested == "auto" and routing_policy == "legacy":
        return "legacy"
    if requested == "auto":
        return "typed-economy" if strategy == "text_only" else "handwritten"
    return requested
