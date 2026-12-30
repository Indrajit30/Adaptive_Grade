# Typed OpenAI grading

The adapter can propose marks for typed explanations and standalone math/statistics work from pasted answers or confirmed PDF mappings. It uses the official OpenAI Python SDK and Responses API with strict JSON Schema. It never approves grades, releases results, executes tools, or accesses other students' submissions. Every accepted AI proposal enters human review.

Implementation verification used mocked HTTP responses, including failure and billing cases. On December 24, 2026, the user authorized one short synthetic math test capped at $0.10. One GPT-6.2 Sol request returned HTTP 200 and the expected 4/4 proposal, with accepted source quotes and a $0.003024 usage-based cost estimate. This confirms that model/account access for this request worked; it is not a grading-quality benchmark. The running app remains offline, and further paid calls require separate authorization.

## Prepare the rubric

Include the actual question in `prompt`, explicit criterion descriptions/points/increments, and the approved expected answer. For `type: math`, `reference_answer` must contain the approved answer or worked solution. The rubric editor exposes question text and reference answer fields; use the existing full JSON editor to select a question type or edit policies/criteria.

Approval still locks the version. Update an already approved rubric by creating a new draft, filling the context and approving it, then add a new submission revision pinned to that version. Missing prompt/reference context goes to review without an API call. Unresolved dependent questions/follow-through and uncertain PDF mappings also go directly to review. No symbolic correctness proof or independent mathematical verifier is implemented yet.

Simple MCQs and final numeric answers continue through local checks, even when OpenAI mode is selected. A failed local check requiring reasoning may use the model if the source/policy/context permits it. Explicit blanks are local; missing, ambiguous, illegible and crossed-out work is never invented or silently converted to zero.

## Activation after authorization

Do not enable this merely because a key exists. Once paid testing is explicitly authorized, migrate the database and configure the backend process:

```dotenv
LLM_PROVIDER=openai
LIVE_API_ENABLED=true
OPENAI_MODEL=gpt-6.2-sol
OPENAI_MAX_OUTPUT_TOKENS=4096
OPENAI_TIMEOUT_SECONDS=45
OPENAI_MAX_REQUEST_BYTES=65536
RUN_BUDGET_USD=5
MONTHLY_BUDGET_USD=25
```

Keep the key in the existing `.env`; never expose it as a frontend variable. Restart the backend after changing settings. Process environment overrides `.env`, so an existing server launched with `LIVE_API_ENABLED=false` remains disabled until restarted with the intended configuration.

In **Submissions**, OpenAI mode becomes available only when the backend is enabled. Each run requires instructor/owner authority and both acknowledgements: paid API use and permission to send the material. The API requires `provider: openai`, `allow_live: true`, and `content_authorized: true` in `POST /api/v1/assignments/{id}/runs`. An offline request remains offline even when the server supports OpenAI.

Only the current answer, its source excerpts and approved question context are sent. Roster fields, pseudonyms, assignment titles, file paths and PDF binaries are omitted. Names or identifying details embedded in answer/question text are not automatically anonymized: remove them and obtain the necessary authorization before live use. `store=false` is sent; this is not a claim of institution approval, regulatory compliance or a particular vendor retention policy.

## Scores and evidence

The model returns exact criterion IDs, decimal strings or null, short visible rationales, flags, and exact quotes under source IDs. The server rejects unknown/missing/duplicate criteria, invalid bounds/increments, unsupported quotes, fabricated source IDs and unrequested fields. Page numbers, bounding boxes, file hashes and character offsets are supplied by the server, not invented by the model. Quote offsets are checked against the original excerpt.

Refusals, incomplete responses, malformed output, timeouts and budget limits produce unresolved proposals and review reasons. The SDK has automatic retries disabled; this phase makes at most one request per eligible question. No verifier/cascade or automatic live retry is implemented. Model output never becomes an approved grade without human resolution and final instructor approval.

## Cost controls

The checked-in catalog records the configured model's Standard text rates, source URL, verification date and expiry. The initial entry is GPT-6.2 Sol, verified December 24, 2026, using the [official model/pricing documentation](https://developers.openai.com/api/docs/pricing). One authorized request has also succeeded on this account. Review/extend the catalog before its expiry or before selecting a different model. Account-specific pricing, regional premiums, taxes or invoice adjustments are not automatically discovered.

Before dispatch, reserve a conservative maximum using UTF-8 request bytes plus protocol/schema overhead and the maximum output-token allowance. Requests are limited to 64 KiB, within the catalog's short-context range. All requests explicitly use the default service tier and no tools. Serialize reservations under a tenant budget lock and enforce the run cap and UTC-month cap, including outstanding holds from prior months. No cheaper fallback model is substituted on budget exhaustion.

On a returned response, estimate cost from uncached input, cached input and all output tokens, including reported reasoning tokens. Known refusal/invalid/incomplete responses still retain their usage cost. Missing usage, ambiguous network failures and timeouts retain the original reservation rather than guessing zero. Completed call records are immutable. If returned cost unexpectedly exceeds its reservation, reject the proposal, record that cost and stop further calls that would breach the ledger caps.

These are local reservations and usage-based estimates, not final provider invoices or a guarantee against every external surcharge. `actual_cost_usd` is retained for API compatibility and is labeled by `cost_basis: token_usage_estimate`; it is null when usage is uncertain. Run details also return reserved cost, unreconciled-call count, model/usage/cost snapshots and sanitized error codes. A provider-invoice reconciliation endpoint is not implemented; uncertain holds remain in place until an audited settlement mechanism is added. Provider-side account spend controls are an additional boundary, not replaced by this ledger.

Provider calls and their accounting complete before the score-writing transaction. A later database failure may fail the grading run, but cannot erase recorded charges. Replaying a run idempotency key returns the recorded run and never silently repeats its paid calls. Process-crash recovery remains manual; a GRADING run is not automatically resent.

## Verification

`make check` verifies the adapter with SDK mock transport; it makes no paid calls. With a dedicated disposable `TEST_DATABASE_URL`, it also tests the full mocked pipeline and competing PostgreSQL reservations. `make frontend-check` covers the mode/consent UI and existing workflows. No new sample PDFs are required for this integration.

Official references: [Responses quickstart](https://developers.openai.com/api/docs/quickstart), [structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs), [Python SDK](https://github.com/openai/openai-python), [GPT-6.2 Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol).
