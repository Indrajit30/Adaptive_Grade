# ADR 0004: explicit typed grading with durable provider accounting

Status: implemented. One user-authorized synthetic paid smoke test passed on December 24, 2026. The application remains offline; this is not blanket authorization for further calls.

Use one official OpenAI adapter with the Responses API, strict schema, no tools, no stored conversation, bounded input/output and SDK retries disabled. Preserve offline behavior by default, including idempotency hashes for prior offline runs. A live run requires server enablement, instructor authority and explicit per-run paid-use and material authorization.

Add approved question text and reference answer fields without mutating existing rubric versions. Keep deterministic grading for simple MCQ/numeric work. Send only the current answer and approved context; source quotes are assigned neutral IDs and mapped back to real evidence by server validation. Reject fabricated or normalized-away quotes. Every AI proposal needs human review. Dependency/follow-through verification, image interpretation, symbolic math checks and learned routing remain deferred.

Reserve funds in an independent database transaction before a request. A per-tenant row lock serializes run/month scope checks; unresolved reservations remain held. Record usage, pricing snapshot, actual model, request/response IDs, sanitized errors and the validated proposal. Preserve charges even when score persistence fails. Collect all paid-call results before writing score rows to avoid cross-connection lock conflicts and accidental rollback of accounting. Final call records and original reservation metadata are immutable through database guards.

Separate usage-derived estimates from final invoices. Unknown billing remains reserved and visible; no zero-cost assumption or unbounded retry is permitted. This slice does not include an invoice-reconciliation interface, async restart recovery or a quality benchmark. A model key does not establish permission to incur charges or process private student data.

UI changes are limited to context fields, an explicit mode selector/acknowledgements and accurate cost labels. Keep the broader usability redesign for the separate UI task requested by the user. Do not add sample PDF artifacts.
