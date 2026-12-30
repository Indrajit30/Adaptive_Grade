# Scan preparation

In **Submissions → PDF or image**, select one PDF/image or multiple files belonging to one student. Each file is uploaded privately with its own unchanged bytes and checksum. For separate students, continue using **Batch PDFs**.

The **Arrange pages for one student** panel provides clockwise rotations of 0°, 90°, 180° and 270°, plus **Move up/down** controls. Thumbnails show the proposed orientation. Every page of each selected upload must appear exactly once. A saved unconfirmed upload can be added from the same assignment; sources must use the same approved rubric version. This does not automatically identify which files belong to a student: the instructor makes that selection.

Choose **Apply layout and start fresh mapping**. The server creates a separate immutable PDF and document record. Originals, previous prepared copies and earlier saved transcriptions remain available. The new copy starts with fresh mapping/page checks and no attached transcriptions. Confirm its question mappings and all page decisions before grading. Cross-document transcription IDs are rejected. Applying a layout to an already confirmed paper is rejected; upload a new source to revise that paper. Repeated identical requests with the same key return the same prepared document; a changed layout requires a new key.

For one-file uploads, preparation is optional. Multiple files cannot enter mapping as one paper until the layout is applied. An interrupted upload can be retried without uploading already completed files again in that session. Originals also remain accessible through the saved-upload selector after reopening the app.

## Evidence and originals

Prepared-page text offsets, previews, region crops and grade highlights all use the saved prepared PDF. Each prepared page also records the original document/file IDs, original checksum/page, and cumulative clockwise rotation relative to the original displayed orientation. Chained layouts flatten this provenance back to the original upload. The same original page cannot appear twice through overlapping prepared copies.

Confirmed answers retain both prepared-page references and inverse-mapped original region references. The prepared PDF's checksum is the primary grading evidence hash; original file hashes, page numbers and normalized regions remain in the answer's provenance. Select **Compare unchanged original** beside a prepared preview to inspect the original with its corresponding highlights. Both the prepared PDF and original upload have separate download links. This comparison is also available in read-only recovery inspection.

JPEG EXIF orientation and a PDF's existing page rotation are part of the original displayed orientation. A layout's additional quarter-turns compose relative to that orientation. Originals are neither rotated nor rewritten. Visible annotations and form fields are retained when copying PDF pages; external navigation links are omitted. This step does not deskew, adjust contrast, discard pages, infer missing work or perform automatic OCR.

Original-source checksums are rechecked for prepared previews/downloads, confirmation and grading, including background publication. A changed or missing original blocks that operation. Confirmed mappings, grade attempts, approvals and completed jobs keep their existing integrity/history protections. Backup archives include original uploads, intermediate prepared PDFs, the final source, saved crops and provenance records; restore uses the existing schema and guards.

## Limits and verification

Preparation accepts at most 100 pages, also bounded by `MAX_UPLOAD_PAGES`. The default per-source and output limit is 20 MiB. Selected input bytes, including four-byte framing per file, are bounded by `PREPARATION_MAX_BYTES` (default 100 MiB). Direct image inputs additionally share `PREPARATION_MAX_IMAGE_PIXELS` (default 80 million), alongside the per-image pixel/dimension checks. The local subprocess retains CPU/time, Linux memory and output limits; it receives source bytes and page instructions with a cleared environment. An oversized output is rejected before creating a source/document record. These are prototype resource bounds, not a hardened document sandbox.

No new schema migration, dependency or paid feature is required. AI improvements, user accounts and deployment remain deferred. DOCX extraction is the next document-format step.

Synthetic checks cover rotations and pixel-level crop alignment in all four orientations, existing PDF rotation and annotations, page order, combined image papers, immutable originals/transcriptions, original hash changes during background computation, tenant/viewer access, different assignment/rubric rejection, duplicate/omitted/out-of-range pages, size/pixel bounds, idempotent replay, background review gates and backup/recovery parity. Frontend checks cover multiple-file retries, explicit layout application, ordering/rotation payloads, fresh review requirements and original evidence comparison. No user-facing sample images or PDFs are generated.
