# Reviewing handwritten answers

Open **Submissions → PDF, image or DOCX** and upload one student's paper. Choose **Continue a saved paper** to return to an earlier upload. When paid reading is enabled, **Read paper** reads the answers after you confirm the reading budget and permission to process the material. Uploading or opening a paper does not start paid work.

## What the colors mean

- **Red — Not read:** the app has no answer text, or part of the answer is still unread. This does not mean the student left the answer blank.
- **Amber — Needs checking:** draft text is available. Compare it with the original paper and correct anything unclear.
- **Green — Checked:** the available answer text has been checked and saved. This does not approve a grade or replace the final paper review.

A reading job can finish examining every page while leaving some pages unread. The screen shows those pages and provides **View page** buttons. Processing completion is not presented as successful extraction of every answer.

If the exact same PDF was uploaded previously and has additional saved answers, **Open saved answers** opens that earlier paper. An unread question can also show **Open saved Q1 answers** (or the relevant question). This navigation makes no AI request and does not copy records, merge submissions, change previous charges or approve text. Matching requires the same tenant, assignment, pinned rubric, source hash and file type.

## Check or edit an answer

Use **Check Q1 · page 1** beside a draft to open its original answer area and editable text. To type a reading yourself, choose **Find Q1 on the paper**, or open **Check or edit an answer**. Draw a box around the answer on the original page, or choose **Use whole page**. Numeric box edges are available only under **Fine-tune selection (optional)**; normal review does not require coordinates.

Choose the question, copy exactly what the student wrote, and select the reading status. Do not solve or correct the student's mathematics during transcription. Keep unreadable symbols as `[unclear]` and choose **Still unclear**. Choose **Blank — no answer written** only after inspecting the original. Changing the page or question clears an unrelated draft rather than carrying its text into another answer.

For an AI reading, enter what you checked or corrected. Tick **I checked this answer against the original page**, then choose **Save checked answer**. Editing the text, status or reason clears that acknowledgement. Draft AI text alone cannot be saved as a human-confirmed answer. Earlier readings, source images and reading notes remain available in optional sections.

Review every source page, enter a student label, and confirm the complete paper before starting grading. The required **Page N review** control is above the original page preview. **Finish preparing this paper** shows the exact remaining requirements, page-review progress and shortcuts to unfinished pages. Tick the final confirmation last; changing a page review or answer clears that acknowledgement. Adding a paper does not itself start paid grading. Saved checked answers are immutable records; corrections create new records. Source/question boundaries, exact AI proposal provenance, tenant/course permissions and grade approval gates remain enforced by the server. Unread or unresolved work must not become zero marks automatically.

## Optional extra AI reading

**Ask AI to read this answer (paid)** sends only the selected answer crop. It requires instructor access, enabled live and vision settings, a per-request cap, and explicit paid-use/material permission. The answer key and human reference score are excluded. A new reading can incur an additional charge; opening a saved reading does not.

Estimated costs are based on recorded token usage, not reconciled invoices. Unknown costs retain reservations. Paper/workspace caps and lease fencing apply to automatic jobs; manual region requests retain individual caps and the shared workspace ledger. Full cost reports remain available through the local cost-report command.

## Implementation notes

Original sources and exact AI crop bytes remain privately stored and hashed. Migration 0007 introduced immutable human transcriptions and region requests; migration 0010 added durable automatic reading jobs. The worker uses a bounded mini-to-strong-model recognition cascade with saved provenance and interrupted-request recovery. The current UI refinement does not alter routing, model selection, spending limits or the grading policy.

See [the recognition plan](recognition-plan.md) for recognition preparation, remaining limits and evaluation guidance. Completed processing, valid output schemas and similar overall grades do not establish handwriting or grading accuracy. Human comparison remains required.
