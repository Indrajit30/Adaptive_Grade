import re
from decimal import Decimal, InvalidOperation

from backend.app.domain.grading import CriterionScore, Evidence, GradeResult
from backend.app.domain.requests import TypedAnswer
from backend.app.domain.rubric import AnswerStatus, Question


def unresolved(question: Question, answer: TypedAnswer, flag: str) -> GradeResult:
    return GradeResult(
        question_id=question.id,
        answer_status=answer.status,
        flags=[flag],
        criteria=[CriterionScore(id=c.id, points=None, reason=flag) for c in question.criteria],
    )


class DeterministicGrader:
    def grade(self, question: Question, answer: TypedAnswer, evidence: Evidence) -> GradeResult:
        if answer.status not in {AnswerStatus.ANSWERED, AnswerStatus.BLANK}:
            return unresolved(question, answer, answer.status.upper())
        if answer.status == AnswerStatus.BLANK:
            return GradeResult(
                question_id=question.id,
                answer_status=answer.status,
                criteria=[
                    CriterionScore(id=c.id, points=Decimal(0), reason="Explicit blank answer")
                    for c in question.criteria
                ],
            )
        if question.depends_on or any(question.policy.model_dump().values()):
            return unresolved(question, answer, "POLICY_REQUIRES_REVIEW")
        if len(question.criteria) != 1 or question.expected is None:
            return unresolved(question, answer, "PARTIAL_CREDIT_REQUIRES_REVIEW")
        text = answer.text.strip()
        if question.type == "mcq":
            if not re.fullmatch(r"[A-Za-z]", text):
                return unresolved(question, answer, "INVALID_CHOICE")
            correct = text.upper() == question.expected.choice.strip().upper()
        elif question.type == "numeric":
            if len(text) > 128 or not re.fullmatch(
                r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?", text
            ):
                return unresolved(question, answer, "INVALID_NUMERIC_VALUE")
            try:
                value = Decimal(text)
                expected = question.expected.value
                tolerance = max(
                    question.expected.abs_tol, abs(expected) * question.expected.rel_tol
                )
                correct = abs(value - expected) <= tolerance
            except InvalidOperation:
                return unresolved(question, answer, "INVALID_NUMERIC_VALUE")
        else:
            return unresolved(question, answer, "UNSUPPORTED_DETERMINISTIC_TYPE")
        criterion = question.criteria[0]
        return GradeResult(
            question_id=question.id,
            answer_status=answer.status,
            criteria=[
                CriterionScore(
                    id=criterion.id,
                    points=criterion.max_points if correct else Decimal(0),
                    evidence=[evidence],
                    reason="Matches approved answer"
                    if correct
                    else "Does not match approved answer/tolerance",
                )
            ],
        )
