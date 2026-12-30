# Current workspace testing mode

Current main UI: **Grade exam → Results**. Upload the marking scheme and exam, then choose Grade exam. Reading and grading are automatic; results show marks, cost and a short recheck notice. Intermediate human-review forms are removed. See [the current automatic flow](automatic-grading.md). Older manual/demo procedures below remain development/API reference.


The local app now permits real OpenAI recognition and grading under the user's $1 shared testing limit. Previous costs and unknown-charge reservations count toward that cap. The configured monthly and per-request limits are both $1; do not increase them without authorization. The API key has not changed. Paid-use/material acknowledgements remain unchecked by default, and final grades still require human approval. `make check` always forces fake/offline settings even with the live workspace configuration.

The first full-paper feasibility comparison is saved privately at `.local/full-paper-trial/REPORT.md`: the extraction-first route remained unresolved, while the direct-image baseline proposed 100 versus the human reference 93. This single paper is not a reliability result. No diagnostic result was promoted to a confirmed reading or official grade. Use per-criterion human marks and additional held-out exams to evaluate disagreement, review effort and costs separately.

# Start-to-finish testing guide

The local app is ready for functional testing. It currently uses fake inference with live API and vision disabled. Local extraction, manual transcription, configured MCQ/numeric/math checks, mapping, queues, human review and export can be tested now with no API spend. Fake-provider written-answer marks are simulated: they do not measure AI grading accuracy. A live accuracy/cost round requires explicit authorization, a total spending limit and permitted source material before enabling the existing adapters.

## Material to keep ready

Use pseudonyms and copies with student names/IDs removed. For each assignment, have the question paper, answer key, maximum marks and an explicit rubric with points by question/criterion. Keep your independent marks/deductions per question; an overall total alone cannot reveal whether compensating errors cancel. Specify permitted methods, units, rounding tolerance, method credit and follow-through/leniency before seeing app proposals.

| Test case | Material | What to check |
| --- | --- | --- |
| Full-mark handwritten paper | Your full-credit paper and marking breakdown | Correct work should not acquire unsupported deductions; legibility and math interpretation still need verification |
| Middle-mark handwritten paper | Your okayish paper and deductions | Partial credit, correct method/wrong result, follow-through, and the reasons for differences |
| Worst-handwriting paper | That paper, regardless of its score, plus your readable transcription where possible | Unclear regions remain illegible/ambiguous and unresolved; the app must not invent symbols or treat poor handwriting as automatically wrong |
| Existing 93 reference | The supplied handwritten example and key | Compare by question before comparing the overall 93; resolve the key's Q4/Q5 allocation flags first |
| Typed mixed statistics assignment | A short set of MCQ, numeric/calculation and short written answers, with correct and incorrect variants | Exact choice/value rules, tolerances, method versus result marks, written-answer review, units and dependencies |
| The same typed answers in several forms | Canvas/pasted text, selectable-text PDF, plain-text DOCX | Consistent question mapping and configured checks across formats; DOCX reflow is explicit and requires layout review |
| Short conceptual written assignment | A few explanations with a criterion rubric and human marks | Source quotes, ambiguity and reviewer decisions; semantic AI quality is only measurable in an authorized live round |
| Page photographs | Two or more JPG/PNG pages from one paper, including a sideways/reordered version | Multi-image assembly, rotation/order, prepared/original highlights and unchanged downloads |
| Mixed typed/scanned PDF | A typed page plus an image-only answer page and an answer continuing onto another page | Typed extraction and manual region transcription in the same paper; complete multi-page mapping |
| Edge-case copies | Blank answer, missing answer/page, crossed-out answer, ambiguous symbol, and neat but low-scoring work | Distinguish blank/missing/illegible/crossed-out; missing or uncertain marks stay unresolved; poor content and poor handwriting are separate cases |

The four handwritten examples can share one assignment/rubric only if they answer the same exam. Use separate assignments and keys for different exams. The typed PDF/DOCX/paste versions can reuse one small set of answers: they are format comparisons, not additional student examples.

Coding assignments, notebooks and ZIP projects are not part of this test round. The isolated code runner and coding grader are not implemented. You do not need a coding submission ready now. Long research reports and arbitrary symbolic proofs are also outside the current specialized grading coverage; begin with short written answers and the documented math checks.

## Run the tests in this order

1. **Make a baseline backup.** Open Workspace tools → Backups & recovery, create/download/verify a snapshot. Record the current offline mode. Keep the original papers unchanged.
2. **Configure one small typed assignment.** Upload its PDF marking scheme or enter the rubric. Check totals and explicit scoring rules; resolve extraction gaps and confirm the mark distribution. In the existing Handwritten exam validation assignment, the saved key has Q4/Q5 criterion-total mismatches requiring source review. Do not approve a guessed allocation.
3. **Run a single typed paper.** Paste answers, then repeat with PDF and a simple DOCX. Check every mapped question, original preview, answer status and page review. Confirm the mapping. Try grading before confirmation: it should be blocked. DOCX files containing equations/images/complex formatting should ask for PDF export rather than omit content.
4. **Use the handwriting cases one at a time.** Begin with the clearest/full-mark paper, then the 93 reference, middle-mark paper and difficult handwriting. Inspect each page; select answer regions and enter/verify manual transcriptions while offline. Mark truly unreadable work unresolved. An approved rubric and confirmed source mappings are required before grading.
5. **Test preparation.** Upload several photos for one student, change order/quarter-turn rotation, then apply the layout. Confirm the new copy has fresh page checks/mappings. Compare highlighted prepared/original regions and download the unchanged original. Never mix students in one prepared paper.
6. **Grade and record the original proposal.** For offline runs, try the background option. Check progress and review flags. Save the original proposed marks/total (including unresolved values) before correcting anything; otherwise you would be comparing your own final corrections with your reference marks. Missing/unresolved must not become zero. Record differences per question, not just the total.
7. **Review and release.** Inspect evidence, method/calculation reports and earlier attempts. Change a criterion mark with a reason, resolve remaining review flags and approve the final grade. Export should be blocked while a paper in that run remains unapproved/unresolved. After every paper in the run is approved, export CSV and compare pseudonyms, totals and statuses with the app.
8. **Try a small batch.** Use the three additional handwritten papers in PDF batch intake if they share the approved rubric; each must remain a separate pseudonym/submission. Finish mapping individually, then grade together offline. Reopen the assignment/run after refresh to check saved progress. Retry only a failed item. If a job is still queued, cancel/resume it; completed work must remain intact. Fast runs may finish before a manual cancel—do not treat that as a cancellation failure.
9. **Check persistence and recovery.** Save a region transcription before refreshing; unsaved mapping edits may need redoing. Reopen pending uploads and finished review/grade records. Create a new backup and inspect a separate read-only recovery copy, checking rubric, source files, marks and history. Keep restoration separate from the active workspace.
10. **Capture costs and results.** Download current cost CSVs or run `make cost-report` after the test/run. Record human marks, original proposal, final approved marks, transcription corrections, unresolved regions, grading/review time and any error using the private testing-results sheet.

Use a separate copied file for negative tests: an unsupported/renamed file, protected PDF or malformed document should produce a clear rejection without creating a graded paper. Do not damage the original. Reusing a saved upload/run key must not repeat work/charges; a new rubric version must not rewrite earlier approved rubrics or grades.

## Costs during testing

The database already records provider calls, reservations, saved price versions and reported token usage. New cost exports read that ledger without running a model, changing bills or changing grade history.

- `http://127.0.0.1:5173/api/v1/testing/costs/assignments.csv` — totals by assignment, with grading/transcription/shared rubric-setup columns.
- `http://127.0.0.1:5173/api/v1/testing/costs/papers.csv` — attributed cost by student paper, modes and allocation status.
- `http://127.0.0.1:5173/api/v1/testing/costs/calls.csv` — each provider call's stage, model, tokens, saved pricing version, cost estimate/status and attribution.
- `make cost-report` — saves all three CSVs plus a detailed `costs.json` into a timestamped private folder under `.local/testing/costs/`.

These downloads are live snapshots. Saved CSVs do not update themselves; generate/download a new snapshot after testing. Persistent ledger records are retained automatically. Report access is restricted to course owners/instructors, and reports omit answers, prompts, source content, API keys and provider response payloads. Local files use private permissions and are ignored by Git. No temporary app tab was added.

`known_cost_usd` sums reported usage estimates, including failed calls whose usage was reported. `total_estimated_usd` is blank/null if any usage is unknown. `held_usd` is the reservation still held for pending/uncertain calls; it is not a confirmed charge. `budget_exposure_usd` is known estimates plus those holds. Prices are each call's saved rate snapshot, not a new claim about current provider prices, and estimates are not reconciled provider invoices.

Rubric setup is shared once per assignment and is not silently charged to every student. Grading calls link to saved attempts, or to a run with exactly one paper when a failure left no attempt. Transcription costs link to a confirmed document/paper. Unconfirmed document transcription remains separately visible. Failed multi-paper runs can leave grading charges without a reliable paper link: these remain unallocated at assignment level, and affected paper rows say allocation is incomplete. Never interpret an attributed paper subtotal as a fully allocated invoice.

For a later live round, start with one paper per grading run to make failure attribution clear. Begin with a small approved subset and explicit total/per-run caps, then examine accuracy and measured costs before expanding. Live background grading is not supported; the background queue is offline only. Uploading/extracting text, rotating pages, manual transcription and manual review make no API requests. AI rubric drafting, AI region transcription and AI grading can each incur separate usage when enabled. Hardware, storage, hosting and human time are not included in these API reports.

Actual AI-quality evaluation should use your independent per-question marks, preserve pre-review proposals, and keep handwriting/transcription errors separate from grading-policy errors. Four handwritten examples are useful acceptance cases, not evidence of broad accuracy or a reliable average cost across all assignments.
