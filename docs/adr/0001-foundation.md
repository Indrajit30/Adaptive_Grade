# ADR 0001: local modular monolith and offline foundation

Status: accepted for Milestone 0. Workflow details are superseded by [ADR 0002](0002-offline-workflow.md).

Use Python 3.12, FastAPI/Pydantic, SQLAlchemy and Alembic with PostgreSQL. Keep pure rubric/grade contracts in `domain`, HTTP authorization in `api`, and private artifacts behind a storage interface. Keep private source documents and development notes outside version control.

Default configuration is offline, with no provider SDK or paid calls. Presence of an OpenAI key never enables inference. Reject production mode until proper authentication is implemented; demo identity is server-configured and course access is checked. Bind development services to loopback only. No RAG, agent framework, queue, Redis or coding runner is needed for this milestone.

Persist tenant-qualified foreign keys, Decimal marks, rubric versions, attempts, versioned decisions and reviews. Approved-rubric locking, append-only attempt protections, grading transitions and review services will be implemented and tested with the Milestone 1 workflows; table definitions alone do not enforce that behavior. All source data remains private and synthetic. Local storage uses generated scope-bound keys and restrictive permissions. It is a single-machine development adapter, not a hostile multi-user filesystem boundary.

Use SQLite only for isolated offline tests. The migration test can target a dedicated PostgreSQL database through `TEST_DATABASE_URL`; CI provides that database. Never point this test variable at a database you want to keep: the test downgrades the schema.

Defer React/TypeScript/Vite screens to Milestone 1, when their APIs exist. Budgets and provider settings are reserved configuration in this phase; no claim of active ledger enforcement is made before live-call services exist.
