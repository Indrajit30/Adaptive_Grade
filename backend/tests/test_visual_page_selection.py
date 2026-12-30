from backend.app.domain.grading import criterion_status
from backend.app.services.visual_sources import candidate_pages


def test_unmapped_pages_are_not_attached_to_every_question():
    order = ["Q1", "Q2", "Q3", "Q4", "Q5"]
    anchors = {"Q2": [3], "Q3": [4], "Q4": [5], "Q5": [7]}
    pending = [1, 2, 6, 8]
    assert candidate_pages("Q1", order, anchors, pending) == [1, 2]
    assert candidate_pages("Q2", order, anchors, pending) == []
    assert candidate_pages("Q3", order, anchors, pending) == []
    assert candidate_pages("Q4", order, anchors, pending) == [6]
    assert candidate_pages("Q5", order, anchors, pending) == [8]


def test_unanchored_middle_question_retains_candidate_gap():
    order = ["A", "B", "C"]
    anchors = {"A": [1], "C": [5]}
    assert candidate_pages("B", order, anchors, [2, 3, 4, 6]) == [2, 3, 4]


def test_reordered_or_unknown_layout_is_not_silently_pruned():
    order = ["Q1", "Q2"]
    pending = [1, 3, 5]
    assert candidate_pages("Q1", order, {"Q1": [4], "Q2": [2]}, pending) == pending
    assert candidate_pages("Q1", order, {}, pending) == pending


def test_image_limit_is_unprocessed_instead_of_unreadable():
    assert (
        criterion_status(
            {
                "points": None,
                "reason": "VISUAL_CONTEXT_LIMIT",
                "assessment": {"recognition": "uncertain", "observed_status": "illegible"},
            }
        )
        == "unprocessed"
    )
