import base64
import hashlib
import os

import pytest
from pydantic import ValidationError

from backend.app.config import Settings
from backend.app.domain.recognition import RecognitionPlan
from backend.app.providers.pricing import validate_cache_writes
from backend.app.services import recognition
from backend.app.services.documents import suggested_answers
from backend.app.services.pdf_parser import recognition_image, run_pdf_worker
from backend.tests.test_documents import make_pdf


def plan(raw, **changes):
    return RecognitionPlan.model_validate(
        {
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "regions": [{"id": "r1", "question_id": "Q1", "page": 1, "bbox": [0.1, 0.1, 0.9, 0.9]}],
            **changes,
        }
    )


def test_bounded_images_keep_original_and_comparison_variant():
    raw = make_pdf(["Q1: synthetic printed text"])
    settings = Settings(_env_file=None)
    frame = recognition_image(raw, settings, page=1, max_pixels=2000000)
    assert frame["requested_dpi"] == 300
    assert frame["effective_dpi"] < 300
    assert "RENDER_RESOLUTION_CAPPED" in frame["flags"]
    for name in ("original", "variant"):
        image = frame[name]
        assert image["width"] * image["height"] <= 2000000
        png = base64.b64decode(image["png"])
        assert hashlib.sha256(png).hexdigest() == image["sha256"]
    assert not frame["variant"]["validated_improvement"]
    assert frame["bbox"] == [0, 0, 1, 1]


def test_prepare_private_images_and_regions_without_invented_recognition(tmp_path):
    raw = make_pdf(["Q1: method", "Q2: conclusion"])
    original = hashlib.sha256(raw).hexdigest()
    directory = tmp_path / "run"
    report = recognition.prepare(
        raw, plan(raw, expected_page_count=3), directory, Settings(_env_file=None)
    )
    assert report["source_sha256"] == original
    assert hashlib.sha256(raw).hexdigest() == original
    assert report["page_count"] == 2
    assert "EXPECTED_PAGE_COUNT_MISMATCH" in report["flags"]
    assert "PAGE_NOT_SEGMENTED" in report["pages"][1]["flags"]
    assert report["regions"][0]["outcome"]["status"] == "not_run"
    assert report["regions"][0]["outcome"]["raw_transcription"] is None
    assert report["recognition_comparison"]["accuracy"] is None
    assert report["provider_calls"] == 0
    assert os.stat(directory).st_mode & 0o777 == 0o700
    assert os.stat(directory / "manifest.json").st_mode & 0o777 == 0o600
    assert len(list(directory.glob("*.png"))) == 6
    with pytest.raises(FileExistsError):
        recognition.prepare(raw, plan(raw), directory, Settings(_env_file=None))


def test_plans_reject_other_sources_pages_duplicate_ids_and_invalid_boxes(tmp_path):
    raw = make_pdf(["Q1"])
    with pytest.raises(ValueError, match="different source"):
        recognition.prepare(
            raw, plan(raw, source_sha256="0" * 64), tmp_path / "bad", Settings(_env_file=None)
        )
    assert not (tmp_path / "bad").exists()
    bad = plan(raw).model_dump()
    bad["regions"][0]["page"] = 2
    with pytest.raises(ValueError, match="missing source page"):
        recognition.prepare(
            raw, RecognitionPlan.model_validate(bad), tmp_path / "bad", Settings(_env_file=None)
        )
    bad["regions"] *= 2
    with pytest.raises(ValidationError):
        RecognitionPlan.model_validate(bad)
    bad["regions"] = bad["regions"][:1]
    bad["regions"][0]["bbox"] = [0, 0, 2, 1]
    with pytest.raises(ValidationError):
        RecognitionPlan.model_validate(bad)


def test_saved_provider_result_is_source_scoped_and_never_human_approved():
    raw = make_pdf(["Q1"])
    region = plan(raw).regions[0].model_dump(mode="json")
    manifest = {"source_sha256": hashlib.sha256(raw).hexdigest(), "regions": [{"region": region}]}
    envelope = {
        "source_sha256": manifest["source_sha256"],
        "request": {
            "id": "saved",
            "question_id": "Q1",
            "page": 1,
            "bbox": region["bbox"],
            "status": "COMPLETED",
            "error_code": None,
            "model": "mock-model",
            "crop_metadata": {"sha256": "b" * 64},
            "proposal": {
                "text": "sample [unclear]",
                "status": "ambiguous",
                "notes": "Check the symbol",
                "uncertainties": [{"quote": "[unclear]", "description": "unreadable"}],
                "flags": ["HUMAN_TRANSCRIPTION_CHECK_REQUIRED"],
            },
        },
    }
    outcome = recognition.saved_outcome(manifest, "r1", envelope)
    assert outcome.raw_transcription == "sample [unclear]"
    assert outcome.human_review_required
    truth = {
        "reviewed": True,
        "source_sha256": manifest["source_sha256"],
        "region_id": "r1",
        "text": "sample text",
    }
    measured = recognition.compare(outcome, truth)
    assert measured["word_error"]["rate"] == 0.5
    assert measured["grading_accuracy"] is None
    truth["reviewed"] = False
    with pytest.raises(ValueError):
        recognition.compare(outcome, truth)
    envelope["request"]["bbox"] = [0, 0, 1, 1]
    with pytest.raises(ValueError):
        recognition.saved_outcome(manifest, "r1", envelope)


def test_literal_metrics_do_not_claim_accuracy_without_reference():
    assert recognition.error_rate("abc", "adc")["rate"] == pytest.approx(1 / 3)
    assert recognition.error_rate("", "x")["rate"] is None
    with pytest.raises(ValueError):
        recognition.error_rate("x" * 3000, "x" * 3000)


def test_duplicate_page_renders_are_flagged_without_dropping_pages(tmp_path):
    raw = make_pdf(["Q1: identical synthetic page", "Q1: identical synthetic page"])
    report = recognition.prepare(raw, plan(raw), tmp_path / "duplicates", Settings(_env_file=None))
    assert report["page_count"] == 2
    assert report["pages"][1]["duplicate_of_page"] == 1
    assert "DUPLICATE_PAGE_IMAGE" in report["pages"][1]["flags"]


@pytest.mark.parametrize(
    "details",
    [
        {"cache_write_tokens": 1},
        {"cache_write_tokens_details": {"ttl_12h_tokens": 1}},
        {"cache_write_tokens_details": {"ttl_12h_tokens": None}},
    ],
)
def test_unknown_or_nonzero_cache_writes_remain_unpriced(details):
    with pytest.raises(ValueError):
        validate_cache_writes(details)


def test_new_zero_cache_write_fields_are_not_unpriced_usage():
    validate_cache_writes({"cache_write_tokens": None, "cache_write_tokens_details": None})
    validate_cache_writes(
        {
            "cached_tokens": 0,
            "cache_write_tokens": 0,
            "cache_write_tokens_details": {"ttl_12h_tokens": 0, "ttl_30m_tokens": 0},
        }
    )


def test_scanned_answers_are_unread_rather_than_missing():
    extraction = run_pdf_worker(make_pdf(image_only=True), Settings(_env_file=None))
    answers, flags = suggested_answers(extraction, ["Q1", "Q2"])
    assert all(a["status"] == "ambiguous" and not a["ranges"] for a in answers)
    assert "HANDWRITING_RECOGNITION_REQUIRED" in flags
