import json
import os
import subprocess
import sys
from pathlib import Path

from backend.app.config import Settings
from backend.app.domain.source_formats import source_mime
from backend.app.services.workflow import WorkflowError


def recognition_image(content, settings, *, page, bbox=None, dpi=300, max_pixels=12000000):
    mime = source_mime(content)
    if mime not in {"application/pdf", "image/png", "image/jpeg"}:
        raise WorkflowError(422, "Recognition rendering needs a PDF, JPG or PNG")
    options = worker_options(settings, page=page, bbox=bbox, source_type=mime)
    options.update(mode="recognition", dpi=dpi, max_pixels=max_pixels)
    try:
        return json.loads(invoke_worker(content, options, settings))
    except ValueError as exc:
        raise WorkflowError(422, "Recognition image could not be generated") from exc


def prepare_documents(contents, pages, settings):
    size = sum(4 + len(content) for content in contents)
    if size > settings.preparation_max_bytes:
        raise WorkflowError(413, "Selected originals exceed the scan preparation size limit")
    payload = b"".join(len(content).to_bytes(4, "big") + content for content in contents)
    options = worker_options(settings, page=None, bbox=None, source_type="application/pdf")
    options.update(mode="prepare", pages=pages, source_count=len(contents))
    result = invoke_worker(payload, options, settings)
    if not result.startswith(b"%PDF-") or len(result) > settings.max_upload_bytes:
        raise WorkflowError(422, "Prepared PDF exceeds the upload limit or could not be created")
    return result


def run_document_worker(
    content: bytes, settings: Settings, *, page=None, bbox=None, text_source=False
):
    mime = "text/plain" if text_source else source_mime(content)
    if mime is None:
        raise WorkflowError(415, "Upload a valid PDF, JPG, PNG or DOCX file")
    return run_pdf_worker(content, settings, page=page, bbox=bbox, source_type=mime)


def run_pdf_worker(
    content: bytes,
    settings: Settings,
    *,
    page: int | None = None,
    bbox=None,
    source_type: str = "application/pdf",
):
    options = worker_options(settings, page=page, bbox=bbox, source_type=source_type)
    result = invoke_worker(content, options, settings)
    if page is not None and bbox is None:
        if not result.startswith(b"\x89PNG\r\n\x1a\n"):
            raise WorkflowError(422, "Document preview could not be generated")
        return result
    try:
        return json.loads(result)
    except ValueError as exc:
        raise WorkflowError(422, "Document extraction failed") from exc


def worker_options(settings, *, page, bbox, source_type):
    return {
        "mode": "crop" if bbox is not None else "extract" if page is None else "preview",
        "bbox": bbox,
        "page": page,
        "max_bytes": settings.max_upload_bytes,
        "max_pages": settings.max_upload_pages,
        "max_chars": settings.pdf_max_text_chars,
        "timeout": settings.pdf_timeout_seconds,
        "source_type": source_type,
        "image_max_pixels": settings.image_max_pixels,
        "preparation_max_bytes": settings.preparation_max_bytes,
        "preparation_max_image_pixels": settings.preparation_max_image_pixels,
        "docx_max_uncompressed_bytes": settings.docx_max_uncompressed_bytes,
        "max_pixels": settings.vision_crop_max_pixels
        if bbox is not None
        else settings.pdf_preview_max_pixels,
    }


def invoke_worker(content, options, settings):
    try:
        process = subprocess.run(
            [sys.executable, "-m", "backend.app.services.pdf_worker", json.dumps(options)],
            input=content,
            capture_output=True,
            timeout=settings.pdf_timeout_seconds,
            cwd=Path(__file__).resolve().parents[3],
            check=False,
            env={"PATH": os.defpath, "LANG": "C", "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired as exc:
        raise WorkflowError(422, "Document processing timed out; use a smaller file") from exc
    if process.returncode:
        try:
            message = json.loads(process.stdout)["error"]
        except (ValueError, KeyError):
            message = "PDF processing exceeded resource limits or failed"
        raise WorkflowError(422, message)
    return process.stdout
