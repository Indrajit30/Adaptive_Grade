import json

import pytest

from backend.app.providers.part_locator import convert


def test_segmentation_preserves_uncertain_regions_and_unassigned_work():
    proposal = {
        "parts": [
            {"criterion_id": "c1", "bbox": [0, 0.1, 1, 0.4], "anchor": "(a)", "uncertain": True}
        ],
        "unassigned_work": [[0.7, 0.5, 1, 0.9]],
        "warnings": ["Margin calculation has no clear association"],
    }
    assert convert(json.dumps(proposal), {"c1"}) == proposal


@pytest.mark.parametrize(
    "changes",
    [
        {"criterion_id": "unknown"},
        {"bbox": [0.8, 0, 0.2, 1]},
        {"bbox": [-0.1, 0, 1, 1]},
        {"anchor": " "},
    ],
)
def test_segmentation_rejects_unbound_or_invalid_parts(changes):
    part = {"criterion_id": "c1", "bbox": [0, 0, 1, 1], "anchor": "(a)", "uncertain": False}
    part.update(changes)
    with pytest.raises(ValueError):
        convert(json.dumps({"parts": [part], "unassigned_work": [], "warnings": []}), {"c1"})
