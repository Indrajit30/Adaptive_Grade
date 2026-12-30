# AdaptiveGrade

AI-assisted grading for handwritten exams, typed assignments and Python code, with rubric-based scoring, model cascading, bulk uploads and instructor review.

## Why I built this

I work as a grader at my university, where the role pays **$850 per semester**. During the final exams, I had to correct **60 handwritten papers**, which took about **eight hours**.

That experience gave me the idea for AdaptiveGrade. Grading involves more than checking a final answer: it means reading handwriting, matching answers to questions, applying partial credit consistently and explaining where marks were deducted. Repeating that process across dozens of papers takes time and attention.

I wanted to build a tool that could handle the initial reading, question mapping and grading, then let me focus on checking the results and resolving uncertain cases. Students should also be able to see the answer used for grading and why marks were deducted.

## Estimated grading cost

My current working estimate for handwritten exams similar to those used in testing is **$0.16–$0.22 in AI processing per paper**. At that range:

| Papers | Estimated AI processing cost |
| --- | --- |
| 1 | $0.16–$0.22 |
| 60 | $9.60–$13.20 |

This is an estimate for comparable papers, not a fixed price or a measured average across every exam. Page count, answer complexity, image quality, model escalation and reusable cached work affect the actual cost. It excludes hosting, storage and the instructor's review time.

AdaptiveGrade aims to reduce repetitive grading work while keeping explanations and final approval accessible to the grader. The eight hours above describe my manual grading experience; I have not established a benchmark for the app's time savings or accuracy across a large, independently reviewed dataset.

## Features

- **Course organization:** separate assignments and exams, with rename controls and deletion confirmation.
- **Reusable rubrics:** upload a PDF or paste a marking scheme with explicit question numbers and mark allocations.
- **Three submission types:** handwritten PDFs, typed PDFs/pasted answers, and Python source files/pasted code.
- **Bulk uploads:** select up to 100 PDFs, one student per file, with individual progress and transfer retries.
- **Automatic processing:** read the paper, associate answers with questions and grade against the saved rubric.
- **Normal and Lenient modes:** apply the rubric's partial-credit rules, with evidence-grounded flexibility in Lenient mode.
- **Detailed feedback:** see question-level marks, the student's answer, grading explanations and deductions.
- **Targeted review:** identify uncertain questions and show saved reasons for rechecking them.
- **Approval and export:** explicitly approve completed results and download approved paper names and marks as CSV.
- **Cost control:** backend usage records, spending limits, compatible-result caching and durable job recovery.
- **Backup and recovery:** preserve a local workspace and inspect a restored copy separately.

## App walkthrough

### Paper upload

Choose handwritten, typed text or coding submissions after saving the rubric and total marks.

![Paper upload screen with Handwritten, Typed text and Coding choices](imgs/Paper_upload.png)

### Results

See the overall score, question-level marks, approval status and approved CSV download.

![Results screen showing the total, question marks and approved CSV download](imgs/Results.png)

### Grading breakdown

Inspect each question's student answer, awarded marks and explanation, including where marks were deducted.

![Grading breakdown showing student answers, full and partial credit, and deduction explanations](imgs/Grading_Breakdown.png)

## Technology stack

| Area | Technologies | Role |
| --- | --- | --- |
| Frontend | React 19, TypeScript | Course workspace, paper intake, progress, results and review controls. |
| Frontend tooling | Vite, npm | Development server, API proxy, production build and locked frontend dependencies. |
| Styling | CSS | Responsive layouts, status colors, score badges and loading animations. |
| API server | Python 3.12, FastAPI, Uvicorn | HTTP endpoints, document intake and grading/review workflows. |
| Validation and configuration | Pydantic, pydantic-settings | Typed request/response contracts, rubric validation and environment configuration. |
| Database | PostgreSQL, SQLAlchemy, Psycopg | Courses, rubrics, jobs, grading history, approvals and usage records. |
| Database migrations | Alembic | Versioned schema changes. |
| PDF processing | PyMuPDF | Text extraction, page rendering, previews and source-region crops. |
| Additional document support | Python ZIP/XML utilities | Bounded text-only DOCX parsing through the document services; PDF is the main UI upload format. |
| AI integration | OpenAI Python SDK, schema-constrained responses | Visual reading, question mapping and rubric-based grading through configurable model tiers. |
| Local grading checks | Python Decimal, deterministic answer checks, bounded math-expression parsing | Multiple-choice/numeric checks, exact mark arithmetic and rubric-authorized mathematical verification. |
| Background processing | Database-backed jobs, local worker loops and leases | Saved progress, independent paper processing, retries and recovery after interruption. |
| Coding tests | Docker, a digest-pinned Python image | Optional instructor-authored stdin/stdout tests in an isolated, resource-limited runner. |
| File storage | Private local filesystem, SHA-256 hashes | Original documents, crops and backups with source identity/provenance. |
| Backend testing | pytest, HTTPX, FastAPI TestClient | Workflow, validation, provider mocks, access controls and persistence tests. |
| Frontend testing | Vitest, React Testing Library, jsdom | UI behavior and workflow tests. |
| Code quality | Ruff, Prettier, TypeScript checks | Formatting, linting and type validation. |
| Development and CI | uv, Make, Docker Compose, GitHub Actions | Reproducible dependencies, local services and automated checks. |

The current architecture uses local workers and database-backed queues. Model choices and prices are configuration rather than hard-coded assumptions about which models every account can access.

## Workflow

1. **Create or select a course.** Open an assignment or exam within that course.
2. **Save the rubric and total marks.** Use a PDF or pasted text. Allocations must be explicit and add up to the total.
3. **Choose the submission type.** Handwritten, Typed text or Coding. Select Normal or Lenient grading.
4. **Add the student's work.** Upload a PDF, select multiple PDFs, paste typed answers or supply Python source by question.
5. **Run grading.** The app follows the appropriate reading and grading route, saves progress and returns results.
6. **Inspect the results.** View the total, question marks, student answers and grading explanations. Recheck flagged questions when needed.
7. **Approve and export.** Resolve incomplete marks/open reviews, select **Approve marks**, then download the approved CSV.

```mermaid
flowchart TD
    A[Save rubric and total marks] --> B{Submission type}
    B -->|Handwritten PDF| C[Render original pages and read answers]
    B -->|Typed PDF or pasted text| D[Extract text and match question numbers]
    B -->|Python code| E[Associate source with rubric questions]
    C --> F[Grade against the rubric]
    D --> F
    E --> G[Run optional isolated tests and review source]
    G --> F
    F --> H[Validate marks and flag unresolved issues]
    H --> I[Show results and grading explanations]
    I --> J{Any flagged questions?}
    J -->|Yes| R[Instructor reviews and resolves them]
    J -->|No| K[Approve marks]
    R --> K
    K --> L[Download approved CSV]
```

The review step is needed only for flagged or incomplete results; complete results can go straight to approval.

### Handwritten and typed papers

The app checks whether the document contains usable extracted text and whether the required answers can be associated reliably with rubric questions. A readable printed prompt alone does not mean handwritten answers were extracted.

Clean typed answers follow the text/deterministic grading route. Scanned handwriting, image-bearing answers or incomplete associations use original-page images and visual reading/mapping. Saved transcription can support grading, but a manual transcription is not required first. Original images and source references remain available for review.

Unprocessed or unreadable work stays unresolved rather than being assigned zero. A readable but incorrect answer can receive zero under the rubric.

### Model cascading

The configured tiers are referred to as **Luna**, **Terra** and **Sol** in this project:

| Submission type | First pass | Escalation policy |
| --- | --- | --- |
| Handwritten | Luna | Terra checks unresolved work and relevant deductions. Sol handles larger score disagreements or remaining reading/structure uncertainty. |
| Typed text/PDF | Luna | Terra is used for unresolved criteria. Sol is excluded, including typed-PDF visual fallback. |
| Python code | Local test checks where configured, plus Luna source review | Terra is used for unresolved AI-graded criteria. Sol is excluded. |

New grading runs use half-mark steps or a compatible stricter rubric increment. When Luna and Terra differ by up to **0.5 marks**, the policy accepts Terra's proposal; larger gaps or remaining reading/structure uncertainty may trigger Sol on the handwritten route. Clear criteria are preserved, and missing rubric policy is flagged instead of causing indefinite retries.

Model IDs, routing policies and prices are saved with processing history. Cascading controls when a stronger model is used; it does not guarantee correct marks or calibrated confidence. See [automatic grading](docs/automatic-grading.md).

### Python coding assignments

Upload a UTF-8 `.py` file or paste code for each rubric question. Optional instructor-written input/output cases map to rubric criteria. A test-backed criterion earns its allocation only when all its cases pass; other criteria can receive AI-assisted source review.

Execution uses a configured, digest-pinned Docker image with no network or host mounts, a read-only root filesystem and bounded resources. Source review is shown separately from actual execution. Missing code or unavailable infrastructure leaves affected marks unresolved. The current runner supports Python standard-library programs reading stdin and writing stdout. See [coding setup and limits](docs/coding-grading.md).

### Bulk uploads, caching and costs

Each selected PDF is a separate student's paper and gets its own upload/start identity. Failed transfers can be retried without resending accepted files or restarting queued papers. Keep the page open until transfers finish; accepted jobs continue on the server. After reloading, reselect only files that were not queued. Browser files are not persisted.

Compatible saved readings/results can be reused when the source and grading context match. A new or forced run can incur charges. Usage records retain model, token counts, saved prices and unknown-charge reservations. Costs are hidden in the main UI but remain available through private backend reports using `make cost-report`. See [bulk upload behavior](docs/batch-intake.md).

## Run locally

Requires Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 22.12+ and Docker with Compose. Node.js 24 is used in CI.

For a **new checkout**:

```sh
cp .env.example .env
make install
make frontend-install
make db
make migrate
make seed
make serve
```

`make seed` creates the local demo identity and synthetic examples. Do not run it against a workspace whose contents you intend to preserve. Keep an existing `.env` rather than copying over it.

In another terminal:

```sh
make frontend-dev
```

Open **http://127.0.0.1:5173**. API documentation is at **http://127.0.0.1:8000/docs**. PostgreSQL binds to loopback port 5432 by default; a local PostgreSQL instance can be used by changing `DATABASE_URL` in `.env`.

### Rubric example

A minimal pasted answer key for a three-mark multiple-choice assessment is:

```text
Q1) a 1 mark
Q2) b 1 mark
Q3) c 1 mark
```

See [rubric formats](docs/rubric-import.md) for allocation and source requirements.

### Enable live AI

The example configuration keeps `LLM_PROVIDER=fake`, `LIVE_API_ENABLED=false` and `VISION_TRANSCRIPTION_ENABLED=false`. Offline mode exercises the workflow with deterministic checks and synthetic proposals; it does not recognize real handwriting.

Live inference requires your own API key, supported model/pricing configuration and explicit spending limits. Never commit `.env` or API keys. See [OpenAI configuration](docs/openai-grading.md). The coding runner is separately opt-in; it is disabled in the example configuration.

## Architecture

```text
React + TypeScript UI
        |
        v
FastAPI API and workflow services
        |
        +-- PostgreSQL: rubrics, jobs, marks, reviews, approvals and usage
        +-- Private local storage: originals, previews, crops and backups
        +-- Local workers: extraction, recognition and grading orchestration
        +-- Grading strategies: deterministic checks, math checks and AI tiers
        +-- Optional Docker runner: instructor-authored Python tests
```

Domain contracts are separate from HTTP handlers and model providers. Original documents and grading attempts are preserved, corrections append audited decisions, and totals are computed on the server. Approval requires instructor authority, complete marks and no open reviews. CSV downloads include only approved/exported, non-archived papers and escape spreadsheet formula-like names.

| Location | Contents |
| --- | --- |
| `backend/app/` | API, domain contracts, grading strategies, providers and workflow services. |
| `backend/migrations/` | Versioned database migrations; run `make migrate` after upgrades. |
| `frontend/src/` | Course navigation, intake, progress, results and review interface. |
| `fixtures/synthetic/` | Synthetic grading examples only. |
| `docs/` | Implementation and operating guides. |
| `imgs/` | UI screenshots used in this README. |

## Checks

```sh
make repository-check
make check
make frontend-check
```

Tests use synthetic fixtures and mocked inference. PostgreSQL checks require a **disposable** database because they recreate project tables:

```sh
TEST_DATABASE_URL=postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/DISPOSABLE_TEST_DB make check
```

GitHub Actions runs the repository check, backend checks against disposable PostgreSQL, and frontend formatting, tests and build. It does not need an OpenAI secret. Local validation has included 608 backend tests and 108 frontend tests; nine opt-in Docker execution checks were skipped in that full run. Workflow tests are separate from a benchmark of grading accuracy.

## Current scope

AdaptiveGrade is a **local development prototype**. Authentication uses a fixed demo identity; public deployment and multi-tenant code execution are not supported. Production authentication, deployment, retention automation, broader language support and multi-file coding projects remain future work.

Uploads, grades, databases, backups and private cost reports stay under ignored local storage. The document parser and local code runner are bounded development tools, not hardened public hosting services. See [backup and recovery](docs/local-backups.md) and [contributing](CONTRIBUTING.md).
