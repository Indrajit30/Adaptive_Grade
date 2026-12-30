import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.main import app
from backend.app.models import ProviderCall, Run
from backend.app.providers.pricing import load_price
from backend.app.seed import ASSIGNMENT_ID, RUBRIC_ID, seed
from backend.app.services import budget, workflow
from backend.tests.test_openai_grading import live_settings, mock_sdk, setup_math

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="Disposable PostgreSQL not configured"
)


def test_postgres_concurrent_reservations_cannot_overbook_run():
    url = os.environ["TEST_DATABASE_URL"]
    config = Config("alembic.ini")
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            seed(session)
            tenant = get_settings().dev_tenant_id
            run = Run(
                tenant_id=tenant,
                assignment_id=ASSIGNMENT_ID,
                rubric_version_id=RUBRIC_ID,
                idempotency_key=str(uuid4()),
                spend_cap_usd=Decimal("1"),
                provider="openai",
            )
            session.add(run)
            session.commit()
            identifier = run.id

        def reserve_once(_):
            try:
                return budget.reserve(
                    engine,
                    tenant_id=tenant,
                    run_id=identifier,
                    run_cap=Decimal("1"),
                    monthly_cap=Decimal("25"),
                    amount=Decimal("0.6"),
                    model="gpt-6.2-sol",
                    prompt_version="test",
                    input_hash="a" * 64,
                    pricing=load_price("gpt-6.2-sol").snapshot,
                )
            except budget.BudgetExceeded:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve_once, range(2)))
        assert sum(value is not None for value in results) == 1
        budget.finish(
            engine,
            next(value for value in results if value is not None),
            usage_cost=Decimal(0),
            usage={},
            request_id=None,
            response_id=None,
            response_model=None,
            result=None,
            error_code=None,
        )
    finally:
        engine.dispose()


def test_postgres_mocked_openai_pipeline_and_ledger_guards(monkeypatch, tmp_path):
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    settings = live_settings(tmp_path)
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    try:
        with Session(engine) as session:
            seed(session)
            app.dependency_overrides[get_session] = lambda: session
            with TestClient(app) as client:
                identifier, payload = setup_math(client, count=2)
                calls = mock_sdk(monkeypatch)
                result = client.post(f"/api/v1/assignments/{identifier}/runs", json=payload)
                assert result.status_code == 202, result.text
                assert result.json()["provider_call_count"] == 2
                assert len(calls) == 2
                row = session.scalar(
                    select(ProviderCall).where(ProviderCall.run_id == result.json()["id"])
                )
                assert row.usage_cost_usd > 0
                for statement in [
                    "UPDATE provider_calls SET usage_cost_usd = 0",
                    "DELETE FROM provider_calls",
                ]:
                    with pytest.raises(IntegrityError):
                        session.execute(text(statement))
                    session.rollback()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
