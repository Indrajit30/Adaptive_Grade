# Contributing

Use Python 3.12, uv and Node.js 22.12+ (24 in CI). Follow the setup in README.md and run `make check` and `make frontend-check` before submitting changes.

Use synthetic fixtures and mocked providers. Do not add real student papers, names, grades, rubrics, API responses, screenshots, credentials, database dumps or private cost reports. `.env.example` contains safe development defaults; `.env` and local storage must stay ignored. Run `make repository-check` before committing.

Keep domain validation independent of HTTP and model providers. Preserve immutable originals, append-only grading history, tenant/course permissions, revision checks, nullable unresolved marks and human approval before release. Use Decimal for marks and server-computed totals. Add regression coverage when changing these boundaries.

Do not run paid inference as part of automated checks. Use a dedicated disposable PostgreSQL database for tests with `TEST_DATABASE_URL`; those tests may recreate tables. Coding execution tests are opt-in and use synthetic programs in the bounded, digest-pinned Docker runner, never host execution of submitted code.

Keep pull requests focused and describe the behavior change and validation performed. Do not modify live workspaces, budgets or saved grading results as part of repository maintenance.
