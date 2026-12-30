# ADR 0005: PostgreSQL-backed local PDF intake queue

Status: implemented for local PDF extraction; broad UI redesign and asynchronous grading remain deferred.

The user authorized batch PDF intake, persistent progress and safe resume/retry as the next incremental slice. Store a batch manifest pinned to an approved rubric, independent paper jobs, immutable action receipts and per-lease extraction attempts in migration 0008. Reuse the existing bounded PDF subprocess and private source storage. Require human page/mapping/transcription confirmation before a paper becomes gradeable.

Use a PostgreSQL queue with an optional FastAPI lifespan thread and a standalone CLI, adding no service or dependency. PostgreSQL row locks with SKIP LOCKED serialize claims; lease tokens fence cancelled or superseded workers. Finish document creation and the job/attempt result in one transaction. Never hold database locks while parsing. Access is rechecked before parsing and finalization; accepted bytes and completed history remain immutable. Retry only interrupted local work automatically, with a bounded recovery count. Explicit retries reuse the accepted source.

This narrows the handoff's later Celery/Redis architecture to the currently needed local extraction stage. Keep service functions reusable so Celery can eventually invoke them; do not add Redis or claim the Milestone 4 orchestration gate is complete. The queue has no provider tasks, paid requests, automatic transcription, automatic mapping confirmation or background grading. Existing provider ledgers and synchronous run behavior stay intact.

The API thread is opt-in and serial. A database queue survives API/browser restarts without depending on a process-local task list. At-least-once parsing is acceptable; token fencing and atomic publication prevent duplicate documents. Cancellation discards pending parser output instead of attempting unsafe thread termination. The lease assumes the existing parser timeout bounds normal work; prolonged database contention can expire a lease and cause redundant extraction, with only the current claimant allowed to publish.

Local upload storage is not a distributed object store. Do not present this as production job infrastructure or a hostile-document sandbox. Retention, recovery of interrupted grading, distributed rate limiting, provider batch APIs and invoice reconciliation remain future tasks. Use synthetic in-memory PDFs for verification and preserve user-provided files untouched.
