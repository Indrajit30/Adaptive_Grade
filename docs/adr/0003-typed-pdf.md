# ADR 0003: local typed-PDF ingestion with confirmed mappings

Status: accepted for Milestone 2a. Remaining Milestone 2 work is listed separately in the checklist.

Keep two entry paths: pasted question-level answers and typed submission PDFs. Both produce immutable answer segments against an approved rubric and share the existing grading/review/export services. PDF ingestion does not upload student material to a model or enable live inference.

Store an immutable original file plus a pending document record pinned to its approved rubric. Validate MIME/magic, size, page count, encryption, parser repair and extraction limits. Run native parsing in a short-lived worker with a cleared environment, timeout/CPU bounds, capped text output and bounded rendering. This reduces failure impact but is not a hostile-document sandbox; Linux and macOS have different memory-limit support.

Store extracted page text and line regions with original page numbers. Normalize regions against the original displayed page after applying the PDF rotation matrix; no source file transformations are saved. PyMuPDF returns extraction coordinates relative to the unrotated page, so the rotation transform is necessary to align preview overlays. See [the official coordinate documentation](https://pymupdf.readthedocs.io/en/latest/classes/page/index.html#modifying-pages). Regression tests compare transformed regions against rendered text pixels rather than merely recomputing the same matrix.

Question headings only suggest mappings. A human checks every question and records a decision for every original page. The server validates exact question IDs, source pages and character ranges, then derives the answer from the persisted extraction. Store the complete confirmation, actor and hash. Any page still needing review and any shared source region causes review flags; missing or illegible text never becomes zero automatically. Original-source hashes are rechecked before confirmation, preview and PDF grading.

Only a confirmed mapping creates a READY submission. Keep confirmation and submission creation in one transaction. Preserve upload/confirmation idempotency and lock document revisions for concurrent confirmation. Database and ORM guards prevent editing original extraction or confirmed documents. PDFs are downloaded as attachments; private raster previews and source-aware evidence are used inside the review interface.

Do not claim completed OCR, handwriting recognition, template registration, PDF/DOCX rubric extraction, vision grading, or live-provider support. These remain separate work. Text grading is still a labeled fixture adapter; real typed PDF extraction does not imply real language-model grading.
