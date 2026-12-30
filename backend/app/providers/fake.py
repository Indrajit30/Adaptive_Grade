"""Exact synthetic fixture lookup. This performs no inference and has no API client."""

import json
from pathlib import Path

from backend.app.domain.grading import CriterionScore, Evidence, GradeResult
from backend.app.domain.requests import TypedAnswer
from backend.app.domain.rubric import AnswerStatus, Question, Rubric
from backend.app.graders.deterministic import DeterministicGrader, unresolved

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures/synthetic"


class FakeTextGrader:
    def grade(self, question: Question, answer: TypedAnswer, evidence: Evidence) -> GradeResult:
        if answer.status != AnswerStatus.ANSWERED:
            return DeterministicGrader().grade(question, answer, evidence)
        source = Rubric.model_validate_json((FIXTURES / "rubric.json").read_text())
        fixture_question = next((q for q in source.questions if q.id == question.id), None)
        if fixture_question is None or fixture_question != question:
            return unresolved(question, answer, "MOCK_FIXTURE_NOT_FOUND")
        fixture = json.loads((FIXTURES / "mock_grades.json").read_text())
        if fixture["answer_text"] != answer.text:
            return unresolved(question, answer, "MOCK_FIXTURE_NOT_FOUND")
        return GradeResult(
            question_id=question.id,
            answer_status=answer.status,
            flags=fixture["flags"],
            criteria=[
                CriterionScore(**score, evidence=[evidence]) for score in fixture["criteria"]
            ],
        )
