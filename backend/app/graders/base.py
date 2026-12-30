from typing import Protocol

from backend.app.domain.grading import Evidence, GradeResult
from backend.app.domain.requests import TypedAnswer
from backend.app.domain.rubric import Question


class Grader(Protocol):
    def grade(self, question: Question, answer: TypedAnswer, evidence: Evidence) -> GradeResult: ...
