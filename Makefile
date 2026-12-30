UV := uv --cache-dir .local/uv-cache

.PHONY: repository-check cost-report backup recovery-serve recovery-open grading-worker grading-once intake-worker intake-once install db migrate seed serve check lint test frontend-install frontend-dev frontend-check demo pdf-demo sample-pdf
install:
	$(UV) sync --frozen
db:
	docker compose up -d --wait db
migrate:
	$(UV) run --frozen alembic upgrade head
seed:
	$(UV) run --frozen python -m backend.app.seed
serve:
	$(UV) run --frozen uvicorn backend.app.main:app --reload --host 127.0.0.1
lint:
	$(UV) run --frozen ruff check .
	$(UV) run --frozen ruff format --check .
test:
	LLM_PROVIDER=fake LIVE_API_ENABLED=false VISION_TRANSCRIPTION_ENABLED=false RUN_BUDGET_USD=5 MONTHLY_BUDGET_USD=25 $(UV) run --frozen pytest -q
repository-check:
	$(UV) run --frozen python .github/scripts/check_repository.py

check: lint test
frontend-install:
	npm ci --prefix frontend --cache .local/npm-cache --ignore-scripts
frontend-dev:
	npm run dev --prefix frontend
frontend-check:
	npm run format:check --prefix frontend
	npm test --prefix frontend
	npm run build --prefix frontend
demo:
	$(UV) run --frozen python -m backend.app.demo
pdf-demo:
	$(UV) run --frozen python -m backend.app.demo --pdf --output .local/pdf-demo/approved-grades.csv
sample-pdf:
	$(UV) run --frozen python -m backend.app.synthetic_pdf

intake-worker:
	$(UV) run --frozen python -m backend.app.intake_worker
intake-once:
	$(UV) run --frozen python -m backend.app.intake_worker --once

grading-worker:
	$(UV) run --frozen python -m backend.app.grading_worker
grading-once:
	$(UV) run --frozen python -m backend.app.grading_worker --once

backup:
	$(UV) run --frozen python -m backend.app.backup_cli create
export COPY
recovery-serve:
	$(UV) run --frozen python -m backend.app.backup_cli recovery-serve
recovery-open:
	$(UV) run --frozen python -m backend.app.backup_cli recovery-serve --edit-copy --confirm-copy "$${COPY}"

cost-report:
	$(UV) run --frozen python -m backend.app.cost_report_cli
