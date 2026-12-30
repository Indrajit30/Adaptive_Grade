# Batch PDF intake

## Main automatic workflow

In **Grade exam / Grade assignment**, choose Handwritten or Typed text → PDF and select up to 100 PDFs, one per student. Click **Grade N papers** once. The same rubric, grading style and source type apply to the selection. Each filename becomes its paper name; each file has separate upload and grading-start idempotency keys. Transfers are sequential and accepted papers enter the existing durable automatic-grading queue immediately. A malformed file or failed request does not block the remaining files. **Retry remaining uploads** reuses accepted documents and frozen start options and skips queued papers, including when a start response was lost.

Keep the browser page open until transfers finish. Already queued jobs survive leaving/reloading the page and reappear under Your papers; pending browser files do not. After a reload, reselect only PDFs that were not queued. Files and student names are never saved in browser storage. Defaults remain 20 MiB per PDF and 200 MiB per selection; the existing shared workspace and per-paper spending caps still apply without an increase. There is no provider batch discount or new parallel model policy in this feature. Coding and pasted-text inputs remain single-paper intake.

Open each result, resolve any flagged questions, and select **Approve marks**. Approval is instructor-only, revision-checked and blocked for incomplete results or open reviews. Approved marks are locked and persisted using the existing approval workflow. **Download approved marks (CSV)** collects paper display names and server-computed marks across all runs in the current assignment/exam. Unapproved, failed and archived papers are excluded; spreadsheet formula prefixes are escaped. Renamed paper display names are reflected in subsequent downloads. Downloading never approves, regrades, marks a run exported or invokes AI. The CSV is generated from persisted approved records; it does not rely on browser state.

Pricing controls and summaries are removed from the main UI. The backend cost ledger, private cost reports, reservations and limits remain unchanged.

## Earlier manual intake (API/development reference)

Choose **Submissions → Batch PDFs** after approving a rubric. Select 1–100 PDFs, optionally enter a pseudonym for each file, and click **Upload batch**. The default limits are 20 MiB per PDF and 200 MiB per batch. Filenames are private display labels; duplicate filenames are allowed and each item has its own UUID. Do not include filesystem paths.

A saved manifest pins the selected approved rubric version. Each PDF uploads separately into private storage, then a local worker extracts its text. Uploading another rubric version does not change the batch. The original file and SHA-256 remain fixed after acceptance. A malformed paper fails independently; successful papers remain available for review. Polling returns status metadata, not extracted answer text.

**Review mapping** opens that paper in the existing PDF workspace and prefills its optional pseudonym. Review every original page, confirm typed mappings and any handwritten transcriptions, and explicitly add the submission. Extraction alone never creates a gradeable submission. Return to **Batch PDFs** to see **ready for grading**, select confirmed submissions in the submission list, and use the existing grading/review/approval flow. **View submission** opens its results. Background intake never invokes a model, transcribes handwriting, grades answers or releases marks.

## Progress and recovery

| Intake state | Meaning / action |
| --- | --- |
| awaiting upload | Manifest saved; select the original PDF for that row if the browser no longer has it. |
| queued | Original stored; waiting for a worker. |
| processing | A worker holds a time-limited extraction lease. |
| succeeded | Extraction saved; paper still needs mapping review or follows the confirmed submission's grading status. |
| failed | Inspect the error; retry the saved source, or retry then select a PDF if no source was accepted. |
| cancelled | No further result from the cancelled lease can be saved. Retry explicitly to resume. |

The progress bar counts terminal extractions, including failed and cancelled papers; it does not mean grades are complete. Job histories preserve each extraction attempt. Grade-review stages follow the linked submission separately from extraction status.

Open a saved batch to resume after a browser restart. The selector shows the latest 50 batches; older batch IDs remain accessible through the API. Already accepted files remain on the server. Missing browser files must be selected again for the corresponding row; the browser does not persist student files or identities in local storage. While the original selection is open, **Resume selected uploads** replays the same manifest and skips papers already accepted. A same-size replacement for an item that was never uploaded cannot be distinguished from its intended original; check the source preview before confirmation.

A duplicate manifest key with the same payload returns the same batch; changing the manifest under that key is rejected. Repeated uploads of the same accepted bytes return the existing job. Different bytes cannot replace an accepted PDF, even after failure/cancellation. Create a new batch item if the source itself needs replacement. Retry/cancel actions use the displayed revision and an idempotency key; a competing change requires refreshing.

Restarting a worker resumes queued work immediately and reclaims expired leases (120 seconds by default). A stale worker cannot publish after a newer claim or cancellation. Repeated interruption stops after three automatic recoveries; explicit retry resets this recovery count. Permanent parser failures require explicit retry rather than an automatic loop. Cancellation prevents publication; an already running bounded parser may finish before its output is discarded. Source authorization is checked before parsing and again before saving.

## Worker configuration

Run migrations first. The embedded worker is disabled by default so API-only tools and tests never start background database work accidentally. Start it explicitly with:

```sh
INTAKE_WORKER_ENABLED=true make serve
```

It uses the same `DATABASE_URL`, storage root and offline switches as the API. One thread processes local extraction serially; HTTP requests remain responsive and each parser runs in its own bounded subprocess. `--reload` reloads the worker with the API. `/health` reports embedded-worker configuration and thread liveness; `/health/ready` also requires migration 0008. Liveness does not guarantee the database is available.

Alternatively leave the embedded worker disabled and run `make intake-worker` in a separate terminal. Use `make intake-once` to process at most one eligible paper. Multiple processes safely claim different jobs using PostgreSQL row locks and `SKIP LOCKED`. SQLite tests serialize claims with `BEGIN IMMEDIATE`. The UI's worker flag describes the embedded worker only; a separate CLI worker may still be processing.

Configuration defaults:

```dotenv
INTAKE_WORKER_ENABLED=false
INTAKE_POLL_SECONDS=1
INTAKE_LEASE_SECONDS=120
INTAKE_MAX_RECOVERIES=3
INTAKE_MAX_BATCH_BYTES=209715200
```

The lease must exceed `PDF_TIMEOUT_SECONDS` by more than ten seconds. Recovery can involve repeated local extraction but only the current lease may atomically save the document/job/attempt outcome. Database outages leave the lease for recovery; worker logs omit exception bodies and student material.

## API

All endpoints are under `/api/v1`, require tenant/course access, and return private, non-cacheable responses. Create/upload/actions require course write access and reject archived assignments.

- `POST /assignments/{id}/intake-batches`: `rubric_version_id`, `idempotency_key`, `files: [{client_key: UUID, display_name, size_bytes, pseudonym?}]`.
- `GET /assignments/{id}/intake-batches`: latest 50 batch IDs/timestamps.
- `GET /intake-batches/{id}`: per-paper progress, linked document/submission IDs and aggregate counts.
- `POST /intake-jobs/{id}/file`: raw `application/pdf`; job identity supplies upload idempotency.
- `GET /intake-jobs/{id}`: current progress and latest 100 extraction attempts.
- `POST /intake-jobs/{id}/actions`: `action: retry|cancel`, `expected_revision`, `idempotency_key`.

This is a local durable extraction queue. Grading runs still execute synchronously; interrupted grading runs, provider reconciliation, routing and Celery/Redis orchestration remain separate work. The supplied handwritten paper and answer key have not been processed by this step.
