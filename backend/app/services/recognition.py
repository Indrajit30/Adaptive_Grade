"""Local recognition experiment artifacts. No grading, network calls or DB changes."""

import base64
import hashlib
import json
import os
import time
from pathlib import Path

from backend.app.domain.recognition import RecognitionOutcome, RecognitionPlan
from backend.app.services.pdf_parser import recognition_image, run_pdf_worker


def private_file(path, data):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)


def save_json(path, data):
    private_file(path, json.dumps(data, ensure_ascii=False, indent=2).encode())


def image_files(directory, prefix, frame):
    for kind in ("original", "variant"):
        image = frame[kind]
        png = base64.b64decode(image.pop("png"), validate=True)
        if hashlib.sha256(png).hexdigest() != image["sha256"]:
            raise ValueError("Recognition image integrity mismatch")
        name = f"{prefix}-{kind}.png"
        private_file(directory / name, png)
        image["file"] = name
    return frame


def prepare(raw, plan: RecognitionPlan, directory: Path, settings):
    start = time.monotonic()
    sha = hashlib.sha256(raw).hexdigest()
    if plan.source_sha256 != sha:
        raise ValueError("Region plan belongs to a different source PDF")
    extraction = run_pdf_worker(raw, settings)
    count = len(extraction["pages"])
    if any(region.page > count for region in plan.regions):
        raise ValueError("Region references a missing source page")
    # Never overwrite experiments or originals. Directory permissions protect all artifacts.
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    pages, regions, hashes = [], [], {}
    flags = ["MANUAL_REGION_PLAN", "RECOGNITION_ACCURACY_NOT_MEASURED"]
    if plan.expected_page_count is not None and plan.expected_page_count != count:
        flags.append("EXPECTED_PAGE_COUNT_MISMATCH")
    for page in extraction["pages"]:
        number = page["number"]
        frame = image_files(
            directory, f"page-{number:03}", recognition_image(raw, settings, page=number)
        )
        digest = frame["original"]["sha256"]
        if digest in hashes:
            frame["flags"].append("DUPLICATE_PAGE_IMAGE")
            frame["duplicate_of_page"] = hashes[digest]
        else:
            hashes[digest] = number
        frame["embedded_text_characters"] = len(page["text"])
        frame["extraction_flags"] = page["flags"]
        frame["covered_by_regions"] = any(region.page == number for region in plan.regions)
        if not frame["covered_by_regions"]:
            frame["flags"].append("PAGE_NOT_SEGMENTED")
        pages.append(frame)
    for index, region in enumerate(plan.regions, start=1):
        frame = image_files(
            directory,
            f"region-{index:03}",
            recognition_image(
                raw,
                settings,
                page=region.page,
                bbox=region.bbox,
            ),
        )
        outcome = RecognitionOutcome(
            source_sha256=sha,
            region=region,
            status="not_run",
            flags=["RECOGNITION_NOT_RUN", "REGION_COMPLETENESS_REVIEW_REQUIRED"],
        )
        regions.append(
            {
                "region": region.model_dump(mode="json"),
                "images": frame,
                "outcome": outcome.model_dump(mode="json"),
            }
        )
    report = {
        "schema_version": "1.0",
        "pipeline": "recognition-proof-v1",
        "source_sha256": sha,
        "page_count": count,
        "pages": pages,
        "regions": regions,
        "flags": flags,
        "measured_local_preparation_seconds": round(time.monotonic() - start, 3),
        "provider_calls": 0,
        "local_provider_cost_usd": "0",
        "recognition_comparison": {
            "original_vs_variant": "not_measured",
            "accuracy": None,
            "reason": "Requires verified transcription and separately authorized recognition",
        },
        "limitations": [
            "Manual region boundaries; no automatic template registration or segmentation yet.",
            "Gamma/grayscale variant is unvalidated; the unchanged render remains authoritative.",
            "No automatic deskew, perspective correction, shadow removal or OCR is claimed.",
            "Image quality thresholds are review hints, not calibrated recognition confidence.",
            "Missing printed page numbers, grader authorship and answer continuations need review.",
            "No answer key is read and no marks are proposed by this workflow.",
        ],
    }
    save_json(directory / "manifest.json", report)
    return report


def saved_outcome(manifest, region_id, envelope):
    """Adapt an existing paid-service result without repeating a provider request."""
    if envelope["source_sha256"] != manifest["source_sha256"]:
        raise ValueError("Recognition result belongs to another source")
    candidates = [r for r in manifest["regions"] if r["region"]["id"] == region_id]
    if len(candidates) != 1:
        raise ValueError("Unknown recognition region")
    region = candidates[0]["region"]
    request = envelope["request"]
    if (
        request["question_id"] != region["question_id"]
        or request["page"] != region["page"]
        or list(request["bbox"]) != region["bbox"]
    ):
        raise ValueError("Recognition request does not match the original region")
    proposal = request.get("proposal")
    if request["status"] != "COMPLETED" or not proposal or request.get("error_code"):
        raise ValueError("Recognition request is incomplete or uncertain")
    return RecognitionOutcome(
        source_sha256=manifest["source_sha256"],
        region=region,
        status=proposal["status"],
        raw_transcription=proposal["text"],
        provider="openai",
        model=request["model"],
        request_id=request["id"],
        source_crop_sha256=request["crop_metadata"]["sha256"],
        uncertainties=proposal["uncertainties"],
        notes=proposal["notes"],
        flags=list(set(proposal["flags"] + ["REGION_COMPLETENESS_REVIEW_REQUIRED"])),
    )


def error_rate(reference, hypothesis):
    """Literal edit error rate; never infer a missing independent reference."""
    if len(reference) * len(hypothesis) > 4000000:
        raise ValueError("Recognition comparison exceeds the edit-distance limit")
    previous = list(range(len(hypothesis) + 1))
    for i, left in enumerate(reference, start=1):
        current = [i]
        for j, right in enumerate(hypothesis, start=1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (left != right)))
        previous = current
    edits = previous[-1]
    return {
        "edits": edits,
        "reference_length": len(reference),
        "rate": edits / len(reference) if reference else (0 if not hypothesis else None),
    }


def compare(outcome, truth):
    if (
        truth.get("reviewed") is not True
        or truth.get("source_sha256") != outcome.source_sha256
        or truth.get("region_id") != outcome.region.id
    ):
        raise ValueError("Comparison requires an independently reviewed matching reference")
    reference = truth.get("text")
    if (
        not isinstance(reference, str)
        or len(reference) > 20000
        or outcome.raw_transcription is None
    ):
        raise ValueError("Comparison needs reference and recognized text")
    return {
        "character_error": error_rate(reference, outcome.raw_transcription),
        "word_error": error_rate(reference.split(), outcome.raw_transcription.split()),
        "grading_accuracy": None,
        "scope": "Single recognition region; not a grading benchmark",
    }
