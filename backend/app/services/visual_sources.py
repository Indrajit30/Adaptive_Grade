"""Immutable, reproducible image evidence bound to original document coordinates."""

import base64
import hashlib
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.models import (
    AnswerSegment,
    DocumentUpload,
    File,
    Question,
    RubricVersion,
    SourceCorrection,
    SourceImage,
)
from backend.app.services import documents
from backend.app.services import workflow as flow
from backend.app.services.pdf_parser import recognition_image
from backend.app.storage.local import LocalStorage

VERSION = "visual-sources-v1"


def corrected(session, actor, submission_id):
    return list(
        session.scalars(
            select(SourceCorrection)
            .where(
                SourceCorrection.tenant_id == actor.tenant_id,
                SourceCorrection.submission_id == submission_id,
            )
            .order_by(SourceCorrection.created_at, SourceCorrection.id)
        )
    )


def candidate_pages(question_id, order, anchors, unassigned):
    """Bound candidate continuation pages, never assert a verified association.

    Only use ordered anchors when their page ranges agree with rubric order.
    Reordered/interleaved sources retain their unknown context rather than dropping it.
    """
    if question_id not in order:
        return sorted(set(unassigned))
    indexed = [(i, anchors[q]) for i, q in enumerate(order) if anchors.get(q)]
    if not indexed or any(
        max(left) > min(right) for (_, left), (_, right) in zip(indexed, indexed[1:], strict=False)
    ):
        return sorted(set(unassigned))
    index = order.index(question_id)
    earlier = [max(pages) for i, pages in indexed if i < index]
    later = [min(pages) for i, pages in indexed if i > index]
    own = anchors.get(question_id, [])
    lower = min(own) if own else max(earlier, default=0) + 1
    upper = min(later) - 1 if later else float("inf")
    return sorted({p for p in unassigned if lower <= p <= upper})


def unassigned_candidates(session, actor, submission, doc, question_id, unassigned):
    rubric = flow.scoped(session, actor, RubricVersion, doc.rubric_version_id)
    order = [q["id"] for q in rubric.content["questions"]]
    references = {
        q.external_id: list((part.source or {}).get("references", []))
        for part, q in session.execute(
            select(AnswerSegment, Question)
            .join(Question, AnswerSegment.question_id == Question.id)
            .where(
                AnswerSegment.tenant_id == actor.tenant_id,
                AnswerSegment.submission_id == submission.id,
                Question.rubric_version_id == doc.rubric_version_id,
            )
        )
    }
    for correction in corrected(session, actor, submission.id):
        if correction.correction.get("kind") == "structure":
            references[correction.question_id] = correction.correction["regions"]
    anchors = {qid: [r["page"] for r in refs] for qid, refs in references.items()}
    return candidate_pages(question_id, order, anchors, unassigned)


def image(session, actor, document, page, bbox, *, variant="original", dpi=None):
    settings = flow.get_settings()
    resolution = settings.visual_render_dpi if dpi is None else dpi
    if not 200 <= resolution <= 300:
        raise flow.WorkflowError(422, "Visual rendering must use 200–300 DPI")
    config = {
        "renderer": VERSION,
        "dpi": resolution,
        "max_pixels": 7500000,
        "variant": variant,
    }
    key = flow.digest(
        {"source": document.request_hash, "page": page, "bbox": bbox, "config": config}
    )
    row = session.scalar(
        select(SourceImage).where(
            SourceImage.tenant_id == actor.tenant_id,
            SourceImage.document_id == document.id,
            SourceImage.cache_key == key,
        )
    )
    store = LocalStorage(settings.storage_root, settings.max_upload_bytes)
    assignment = flow.assignment_access(session, actor, document.assignment_id)
    if row is None:
        original = documents.original_bytes(session, actor, document)
        rendered = recognition_image(
            original,
            settings,
            page=page,
            bbox=bbox,
            dpi=resolution,
            max_pixels=7500000,
        )
        selected = rendered["original"] if variant == "original" else rendered["variant"]
        png = base64.b64decode(selected["png"], validate=True)
        if hashlib.sha256(png).hexdigest() != selected["sha256"]:
            raise flow.WorkflowError(409, "Visual source integrity check failed")
        saved = store.put(actor.tenant_id, assignment.course_id, png)
        file = File(
            tenant_id=actor.tenant_id,
            course_id=assignment.course_id,
            storage_key=saved.key,
            mime="image/png",
            sha256=saved.sha256,
            size_bytes=saved.size_bytes,
        )
        row = SourceImage(
            tenant_id=actor.tenant_id,
            document_id=document.id,
            file_id=file.id,
            cache_key=key,
            page=page,
            bbox=list(bbox),
            metadata_json={
                **config,
                "width": selected["width"],
                "height": selected["height"],
                "sha256": selected["sha256"],
                "quality": rendered["quality"],
                "quality_flags": rendered["flags"],
                "effective_dpi": rendered["effective_dpi"],
                "original_sha256": document.request_hash,
            },
        )
        try:
            with session.begin_nested():
                session.add(file)
                session.flush()
                row.file_id = file.id
                session.add(row)
                session.flush()
        except IntegrityError:
            # Concurrent graders may render the same immutable crop. Reuse the winner;
            # never roll back unrelated grading history or duplicate the cached image.
            row = session.scalar(
                select(SourceImage).where(
                    SourceImage.tenant_id == actor.tenant_id,
                    SourceImage.document_id == document.id,
                    SourceImage.cache_key == key,
                )
            )
            if row is None:
                raise
        session.commit()
    file = flow.scoped(session, actor, File, row.file_id)
    png = store.read(actor.tenant_id, assignment.course_id, file.storage_key)
    if hashlib.sha256(png).hexdigest() != row.metadata_json["sha256"]:
        raise flow.WorkflowError(409, "Stored image evidence was changed")
    return {
        "png": png,
        "source_id": str(row.id),
        "page": row.page,
        "bbox": row.bbox,
        "source_image_id": str(row.id),
        **row.metadata_json,
    }


def sources(
    session, actor, submission, segment, *, question_id, context="crop", variant="original"
):
    doc = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.submission_id == submission.id,
        )
    )
    if doc is None:
        return [], ["VISUAL_INPUT_UNAVAILABLE"]
    documents.original_bytes(session, actor, doc)
    corrections = [
        c for c in corrected(session, actor, submission.id) if c.question_id == question_id
    ]
    references = list((segment.source or {}).get("references", []))
    for correction in corrections:
        if correction.correction.get("kind") == "structure":
            references = correction.correction["regions"]
    if not any(c.correction.get("kind") == "structure" for c in corrections):
        pending = unassigned_candidates(
            session,
            actor,
            submission,
            doc,
            question_id,
            segment.source.get("unassigned_pages", []),
        )
        references.extend({"page": p, "bbox": [0, 0, 1, 1]} for p in pending)
    if not references:
        references = [{"page": p["number"], "bbox": [0, 0, 1, 1]} for p in doc.extraction["pages"]]
    merged = {}
    for ref in references:
        box = ref.get("bbox") or [0, 0, 1, 1]
        prior = merged.get(ref["page"])
        merged[ref["page"]] = (
            [
                min(prior[0], box[0]),
                min(prior[1], box[1]),
                max(prior[2], box[2]),
                max(prior[3], box[3]),
            ]
            if prior
            else list(box)
        )
    if context == "crop" and set(segment.source.get("flags", [])) & {
        "SOURCE_MAPPING_REVIEW_REQUIRED",
        "SOURCE_OVERLAP",
    }:
        context = "adjacent"
    areas = []
    for page, box in merged.items():
        if context in {"page", "adjacent"}:
            box = [0, 0, 1, 1]
        elif context == "expanded":
            box = [
                max(0, box[0] - 0.12),
                max(0, box[1] - 0.12),
                min(1, box[2] + 0.12),
                min(1, box[3] + 0.12),
            ]
        if (page, box) not in areas:
            areas.append((page, box))
    if context == "adjacent":
        candidates = sorted(
            {
                p
                for page, _ in areas
                for p in (page - 1, page + 1)
                if 1 <= p <= len(doc.extraction["pages"]) and p not in {a[0] for a in areas}
            }
        )
        areas.extend((p, [0, 0, 1, 1]) for p in candidates)
    limit = flow.get_settings().visual_max_images
    if len(areas) > limit:
        return [], ["VISUAL_CONTEXT_LIMIT"]
    pictures = [image(session, actor, doc, p, b, variant=variant) for p, b in areas]
    if sum(len(p["png"]) for p in pictures) > 24 * 1024**2:
        # Retain every selected page and original image. A bounded lower-resolution
        # rendition is preferable to dropping context or dispatching an oversized body.
        pictures = [image(session, actor, doc, p, b, variant=variant, dpi=200) for p, b in areas]
        for picture in pictures:
            picture["input_adaptation"] = "200-DPI rendition to fit the image-request limit"
    if sum(len(p["png"]) for p in pictures) > 24 * 1024**2:
        return [], ["PROVIDER_INPUT_LIMIT"]
    return pictures, []


def detail(session, actor, identifier):
    row = flow.scoped(session, actor, SourceImage, UUID(str(identifier)))
    doc = documents.access(session, actor, row.document_id)
    file = flow.scoped(session, actor, File, row.file_id)
    assignment = flow.assignment_access(session, actor, doc.assignment_id)
    png = LocalStorage(flow.get_settings().storage_root, flow.get_settings().max_upload_bytes).read(
        actor.tenant_id, assignment.course_id, file.storage_key
    )
    if hashlib.sha256(png).hexdigest() != file.sha256:
        raise flow.WorkflowError(409, "Stored image evidence was changed")
    return png
