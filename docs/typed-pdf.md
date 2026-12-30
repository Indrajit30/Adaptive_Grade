# Typed-PDF submissions

This is Milestone 2a: submission PDFs with embedded text, local extraction, explicit question mapping, and source-aware review. It complements pasting Canvas answers. It does not complete the scan/handwriting, DOCX, rubric-extraction or live-provider portions of Milestone 2.

## Use the interface

1. Approve a rubric, open **Submissions**, and choose **Typed PDF**.
2. Upload a PDF. The original is stored privately and hashed. Extraction creates a pending mapping record, not a graded submission.
3. Inspect every original page and its extracted text. Labels such as `Q1:`, `Question 1`, and `1.` can produce draft mappings. Repeated/unknown labels and unusual ordering are flagged. Reading order, repeated headers, formulas, columns and missing pages require human judgment.
4. To fix a mapping, select text in the extracted-text box, choose a question, and replace or append its mapping. Text can come from multiple pages. The server derives the answer from validated source ranges; the client cannot substitute a different answer while claiming PDF evidence.
5. Set an answer status for each question and a review decision for each page. A page may be **checked** or **still needs human review**. The latter flags every question for review. An image-only page is not assumed blank: mark the relevant answer illegible/missing or review the original manually. No OCR or image inference occurs.
6. Enter a pseudonym, acknowledge the mappings, and confirm. Only then does the submission enter the existing grading queue. Confirmed source mappings are immutable; a correction after confirmation uses a new upload/submission revision.
7. Grade and review as before. The review workspace can browse every original PDF page, highlight mapped regions, show the exact typed excerpt, and download the unchanged original. Unknown text continues to use the conservative mock-provider path.

An explicit blank answer can receive zero under the existing grader; missing, ambiguous, crossed-out and illegible answers are kept distinct and routed to review. Do not mark an unreadable scan blank simply because extraction returned no text.

## Reproduce with synthetic data

```sh
make install
make migrate
make sample-pdf
# Generated: .local/demo/typed-statistics.pdf
make pdf-demo
# Generated: .local/pdf-demo/typed-statistics.pdf and approved-grades.csv
```

The full demo creates a new synthetic assignment and scripts its mapping checks and review to demonstrate the pipeline. It must not be used to claim measured grading accuracy or a human-review time saving.

## API

Upload raw PDF bytes with an independent upload idempotency key:

```sh
curl -X POST http://127.0.0.1:8000/api/v1/assignments/ASSIGNMENT_UUID/documents \
  -H 'Content-Type: application/pdf' -H 'Idempotency-Key: pdf-upload-example' \
  --data-binary @.local/demo/typed-statistics.pdf
```

`GET /api/v1/documents/{id}` returns the pinned rubric, extracted pages/lines, flags and suggested mappings. `GET /api/v1/assignments/{id}/documents` lists up to 50 unconfirmed uploads for resuming. Page previews are available at `/api/v1/documents/{id}/pages/{page}/preview`; `/api/v1/documents/{id}/source` downloads the original. All require the same tenant/course permissions as the assignment.

Confirm with `POST /api/v1/documents/{id}/confirm`:

```json
{
  "expected_revision": 1,
  "confirmed": true,
  "pseudonym": "pdf-001",
  "idempotency_key": "pdf-confirm-example",
  "answers": [
    {"question_id":"Q1","status":"answered","ranges":[{"page":1,"start":4,"end":5}]}
  ],
  "page_reviews": [{"page":1,"status":"checked"}]
}
```

This example assumes a one-question, one-page rubric. For the bundled demo, send all three question IDs and both pages, starting from the returned suggestions. Pages are 1-based; source offsets are 0-based Unicode code-point offsets into the returned page text, with an exclusive end. The interface converts browser selections to this representation. Ranges must be ordered and in bounds. Shared ranges across questions flag the answers for human review. Empty ranges can anchor an unreadable page without fabricating a text excerpt.

The response is a normal READY submission. Repeating the exact confirmation returns the same submission; a changed confirmed mapping returns 409. Changed content under an existing upload key also returns 409. A confirmed mapping stays pinned to its original approved rubric even when a newer rubric version is created.

`GET /api/v1/submissions/{id}/source` downloads the source, and `/api/v1/submissions/{id}/pages/{page}/preview` serves a private PNG preview for PDF submissions. Source responses are private/no-store and previews never serve active PDF content inline.

## Limits

Defaults are 20 MiB, 100 pages, 500,000 extracted characters, a 15-second worker timeout and 2 million preview pixels. Configuration is documented in `.env.example`; worker output also caps extracted lines. Malformed/repaired and encrypted PDFs are rejected with actionable errors. PDF processing runs in a short-lived child with a cleared environment and CPU/time limits. Linux adds a 1 GiB address-space limit; macOS does not reliably enforce that memory limit. This is not a hardened production document sandbox or malware scanner. Page previews are bounded views, and the original remains available at full resolution.
