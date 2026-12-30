# Background offline grading

On **Submissions**, select confirmed papers and click **Grade selected**. With the current backend, offline grading creates a saved run and returns immediately. **Grading progress** shows per-paper queued, processing, succeeded, failed and cancelled states. You can navigate away; the worker continues. Reopen a saved run after a browser or API restart. The selector lists the most recent 50 background runs; older IDs remain available through the API.

Each paper is graded and committed independently. One failure leaves the other papers' saved proposals intact. **Review results** opens the original answers, evidence and marks in the existing review workspace. PDF mappings and human-confirmed transcriptions remain prerequisites. Successful grading is still a proposal; every final grade requires instructor approval. CSV export still requires all papers in that run to finish successfully and receive approval.

Use **Retry grading** for a failed or cancelled paper. In the submission queue, **Resume grading** opens its original saved run. A paper has one durable background job: starting a second run for the same paper is rejected, including through the synchronous endpoint. This keeps retries, successful results and the full-run export together. New/corrected source material requires a new submission. Completed jobs cannot be retried or cancelled. Repeated run requests with the same key/payload replay the same run; different inputs under that key are rejected.

**Cancel unfinished papers** leaves successful results intact. Cancellation restores unfinished papers to a state from which their original jobs can be retried. It prevents an in-flight worker from publishing; an already running local computation may finish before its result is discarded. Job/run actions use the displayed revision and an idempotency key. Refresh after a competing change. Job histories preserve all completed, failed, cancelled and interrupted executions separately from immutable question-level grade attempts.

A mixed run remains queued/grading while work remains, then shows **partial** if successes coexist with failed/cancelled jobs. Retry its remaining papers to complete the run. The progress bar counts terminal jobs, including failures/cancellations; it does not count approved grades. Papers already succeeded are never recomputed by a retry.

## Worker and restart recovery

Apply migration 0009 first. The API's embedded grading thread is opt-in:

```sh
GRADING_WORKER_ENABLED=true INTAKE_WORKER_ENABLED=true make serve
```

Alternatively run `make grading-worker` in another terminal using the same database/storage settings. `make grading-once` processes at most one eligible paper. The UI's worker flag describes the embedded thread; a separate CLI worker may be running even when it is false.

Defaults in `.env.example`:

```dotenv
GRADING_WORKER_ENABLED=false
GRADING_POLL_SECONDS=1
GRADING_LEASE_SECONDS=120
GRADING_MAX_RECOVERIES=3
```

Queued papers resume immediately when a worker starts. An interrupted processing job is reclaimed after its lease expires, normally within 120 seconds. Only the current lease token may publish. Repeated interrupted computation stops after three recoveries and requires explicit retry. Failed inputs and grading/persistence errors require explicit retry; they do not loop automatically.

The worker uses the existing local numeric/math/fake-text graders, validates original bytes and a pinned source/rubric fingerprint, and checks course access before computation and before publication. It computes without write locks, then atomically saves a paper's scores, decisions, review items, job outcome and execution history. Assignment/run/job/submission locks serialize finalization and actions; duplicate claimants cannot publish duplicate marks. PostgreSQL uses `SKIP LOCKED`; temporary SQLite tests serialize claims. A database outage leaves the lease for later recovery. Logs omit exception bodies and student material.

`/health` reports grading/intake thread configuration and liveness. `/health/ready` requires migration 0009. Thread liveness is not proof of database availability. This is local job infrastructure, not a production distributed worker service.

## API and compatibility

- `POST /assignments/{id}/runs`: existing run fields plus `execution_mode: background`, `provider: fake`. Default execution remains `synchronous` for existing clients and demos.
- `GET /assignments/{id}/grading-runs`: latest 50 background IDs/timestamps.
- `GET /runs/{id}`: background counts, worker flag, revision and per-paper metadata without answer text.
- `GET /grading-jobs/{id}`: job and latest 100 execution-history entries.
- `POST /grading-jobs/{id}/actions`: `action: retry|cancel`, `expected_revision`, `idempotency_key`.
- `POST /runs/{id}/cancel`: `action: cancel`, `expected_revision`, `idempotency_key`; affects unfinished jobs only.

All endpoints enforce tenant/course access. Creation/actions require write access and reject archived assignments. Saved-state endpoints are private and non-cacheable. Assignment detail includes a `grading_run_id` link for background papers so the UI can resume their original job.

Background execution rejects OpenAI, paid-use flags and material-send consent. The worker never schedules a provider request. Paid runs keep their existing synchronous path, cost ledger and acknowledgements; historical hashes remain compatible. Legacy interrupted synchronous/provider runs are not automatically resumed. Live provider queueing/reconciliation, routing/cascading and Celery/Redis remain later work. No paid test or real student paper was processed in this step.
