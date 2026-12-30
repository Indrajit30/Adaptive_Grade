# ADR 0002: synchronous offline grading and versioned decisions

Status: accepted for Milestone 1.

Keep ingestion explicit: the user maps typed answers to an approved rubric. Store the private source artifact, hash and immutable answer segments. Unknown/missing answers enter review rather than inferred mappings or zero marks. Keep real document parsing out of this milestone.

Use a common grading protocol. MCQ and single-criterion numeric results use local checks; more complex policies/dependencies go to review. The text adapter matches an exact synthetic answer and complete rubric question against a controlled fixture. It proposes partial credit with a nullable interpretation score. Unknown text returns null marks and a mock-fixture flag. This demonstrates the workflow without pretending to provide real language understanding.

Create and commit durable run membership/status before grading, then commit successful proposals together. Unexpected errors roll back provisional scores and persist a FAILED job; a new run key can retry a failed submission. Process interruption recovery and async scheduling are deferred. Idempotency hashes bind each upload/run key to its exact request; unique database constraints and assignment/submission row locks protect duplicate writes in PostgreSQL.

Keep attempts and relational criterion scores append-only. Store the selected question decision separately, including its criterion score snapshot. A review appends the next decision version with the reviewer and reason. Use optimistic revision checks and SQLAlchemy version columns for draft edits, reviews and approval; lock approved rubric versions. Migration 0002 installs PostgreSQL/SQLite triggers to prevent direct updates/deletes of history and modifications to approved rubric contents/questions/criteria. ORM guards provide earlier errors. No approved-grade reopening endpoint is exposed yet.

Owner/instructor roles approve rubrics, release final marks and export. Graders may enter submissions and resolve reviews; viewers only read. Every operation checks tenant/course access. Totals derive from all selected criterion decisions and stay null if incomplete. Export is deliberately strict for this slice: require every submission in the selected run to be approved, then record a hash and immutable snapshot. Escape potentially active spreadsheet cells in untrusted pseudonyms.

Build React/TypeScript/Vite screens around the same APIs, with a source/marks review pane, explicit proposed/approved labels, keyboard-operable controls, and empty/loading/error states. Keep all keys and provider configuration in the backend. Vite proxies API requests locally; no cross-origin auth bypass is added.

This milestone has no live provider, billing ledger, real benchmark, institution data, coding runner or deployment. Zero API spend is literal offline behavior, not evidence of cost savings against a live baseline.
