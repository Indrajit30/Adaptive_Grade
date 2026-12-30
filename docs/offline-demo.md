# Offline API workflow

Start PostgreSQL, migrate, seed and serve using the README. These endpoints use the server's local demo identity. They never call OpenAI. OpenAPI at `/docs` describes the typed request bodies.

Health and existing assignments:

```sh
curl http://127.0.0.1:8000/health/ready
curl 'http://127.0.0.1:8000/api/v1/assignments?course_id=00000000-0000-0000-0000-000000000003'
curl http://127.0.0.1:8000/api/v1/assignments/00000000-0000-0000-0000-000000000004
```

Approve the seeded draft (revision 1 only on a fresh seed):

```sh
curl -X POST http://127.0.0.1:8000/api/v1/rubrics/00000000-0000-0000-0000-000000000005/approve \
  -H 'Content-Type: application/json' --data '{"expected_revision":1}'
```

Prepare a submission request from the synthetic fixture:

```sh
python3 - <<'PY'
import json
from pathlib import Path
data = json.loads(Path('fixtures/synthetic/submission.json').read_text())
data.pop('synthetic')
data['idempotency_key'] = 'example-upload-1'
Path('.local').mkdir(exist_ok=True)
Path('.local/submission-request.json').write_text(json.dumps(data))
PY
curl -X POST http://127.0.0.1:8000/api/v1/assignments/00000000-0000-0000-0000-000000000004/submissions \
  -H 'Content-Type: application/json' --data-binary @.local/submission-request.json
```

Use the returned submission ID in this body for `POST /api/v1/assignments/{assignment_id}/runs`:

```json
{
  "rubric_version_id": "00000000-0000-0000-0000-000000000005",
  "submission_ids": ["REPLACE_WITH_SUBMISSION_UUID"],
  "idempotency_key": "example-run-1",
  "spend_cap_usd": "5"
}
```

The response is HTTP 202 with a durable run ID. This development implementation processes the run synchronously before returning, and clearly reports `mode=synchronous_offline`, `simulated=true`, and actual API cost zero. `GET /api/v1/runs/{id}` reads persisted status. Replaying the same key/body returns the same job; reusing the key with changed input returns 409. Retrying a failed run requires a new key.

`GET /api/v1/submissions/{id}/grades` returns criterion-level proposals, evidence, original typed answers, attempts, open reviews, total (null when unresolved), and the submission revision. `GET /api/v1/reviews?assignment_id={id}` lists open reviews with offset/limit pagination. Resolve one with `POST /api/v1/reviews/{id}/resolve`:

```json
{
  "expected_revision": 1,
  "reason": "Checked the explanation against the approved interpretation criterion",
  "criteria": [{"id":"concept","points":"3"},{"id":"interpretation","points":"1"}]
}
```

All exact criterion IDs are required, and points must respect bounds and increments. A correction appends a decision and closes the original review; it never edits the model attempt. To review an otherwise validated proposal before approval, use `POST /api/v1/submissions/{id}/questions/{question_id}/reviews` with `expected_revision` (the submission revision) and a nonempty `reason`; the interface exposes **Review or change these marks**. Every open review blocks final approval. Reviewers may resolve a missing-source mark explicitly with a reason, but it is never converted to zero automatically. Policy changes need a new approved rubric rather than an ad hoc exception.

Approve with `POST /api/v1/submissions/{id}/approve` and body `{"expected_revision": CURRENT_SUBMISSION_REVISION}`. Only an instructor/owner can approve. `POST /api/v1/runs/{id}/exports` with `{"idempotency_key":"example-export-1"}` returns CSV once every run submission is approved. Reusing that export key returns the recorded snapshot. Exporting an unresolved/unapproved run returns 409 rather than silently excluding rows.

Create an assignment with `POST /api/v1/assignments` (`course_id`, `title`, `max_points`, optional `budget_limit_usd`). Create a draft rubric with `POST /api/v1/assignments/{id}/rubrics` and a rubric document like `fixtures/synthetic/rubric.json`. Edit a draft with `PATCH /api/v1/rubrics/{id}` and `{"expected_revision":N,"rubric":{...}}`. Approval always validates assignment totals and unresolved flags.

Typed submission JSON has `pseudonym`, `idempotency_key`, and `answers`. Every answer has `question_id`, `status`, and `text`. Status is `answered`, `blank`, `missing`, `ambiguous`, `illegible`, or `crossed_out`. Omitted questions become missing; duplicate/unknown IDs are rejected. Blank/missing answers cannot contain text, and answered entries cannot be empty. The stored private JSON artifact omits the pseudonym. Pasted evidence uses the logical first typed-answer page, artifact hash and exact answer excerpt. [PDF submissions](typed-pdf.md) instead retain actual source pages, offsets and regions.
