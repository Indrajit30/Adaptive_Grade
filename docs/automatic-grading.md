# Automatic grading

The main workspace is Courses → Assignments / Exams → Rubric → Papers → Results. Save the total marks and a PDF/pasted rubric once, then choose handwritten, typed or coding intake. The scheme must contain explicit allocations; missing or inconsistent marks stop grading rather than being guessed. Original scheme bytes and grading history are preserved.

## Routing

1. Extract text locally and inspect image, annotation, character and association flags.
2. Clean, fully mapped typed answers use deterministic/math checks and text grading.
3. Scanned handwriting, image-bearing answers or incomplete text associations use layout detection and original-image grading. OCR is supporting evidence; no manual transcription is required first.
4. Return marks and the affected question IDs when a result needs review. View breakdown shows the saved question, student answer and explanation without another model call.

New jobs pin their model/routing policy. Handwritten jobs start with the first configured tier, use the second for unresolved work and deduction checks, and use the third only for consequential disagreement or remaining reading/structure uncertainty. Score differences up to 0.5 accept the second-tier proposal; larger gaps may escalate. New marks follow half-mark increments or a compatible stricter rubric grid. Historical decisions are unchanged.

Typed jobs pin `typed-economy`: first tier, then second tier only for unresolved criteria. No routine deduction audits or third-tier calls, including typed-PDF image fallback. Coding jobs pin `coding-economy`: deterministic test marks plus first/second-tier source review; no third tier. Explicit rubric-policy gaps remain flagged rather than causing indefinite retries. Model IDs are configurable; these policies do not establish calibrated confidence or measured accuracy.

Normal grading follows the rubric's partial-credit rules. Lenient grading permits evidence-grounded credit for sensible methods while respecting maxima and increments. Neither mode invents unreadable work or missing scoring policy. Unprocessed marks remain null, with an incomplete subtotal distinct from a final total.

## Progress, caching and costs

Accepted jobs run durably on the server with leases, stage checkpoints and stable request identities. Saved compatible readings/results can be reused; new or forced runs can incur charges. Unknown provider outcomes retain their reservation. Input-token counting and bounded payloads precede new-image inference reservations. Opening results, breakdowns and manual review does not call a model.

Costs are hidden in the main UI. Backend records retain model, token usage, saved prices, stage, estimated charge and unknown-charge holds. Per-paper and workspace limits still apply. Private `make cost-report` exports separate attributed paper usage from shared rubric setup. Estimates are not provider invoices.

## Approval and export

Manual recheck is optional after grading but required to resolve flagged marks before approval. Saved uncertainty explanations identify the affected subquestion; older records without detailed explanations say so instead of inventing a reason. Corrections use revision-checked, audited decisions and preserve other marks/history.

Approve marks requires instructor authority, a complete result and no open reviews. Approved grades are locked. The assessment-wide CSV contains only approved/exported, non-archived paper names and server-computed marks; formula-like names are escaped. Download does not approve papers or mutate run-export state.

See [bulk PDFs](batch-intake.md), [recognition preparation](recognition-plan.md) and [coding grading](coding-grading.md). Run all database migrations before starting an upgraded app. Public deployment/authentication and calibrated grading evaluation remain separate work.
