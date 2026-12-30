"""Explicitly authorized full-paper trial; no confirmed readings or official grades."""

import argparse
import json
import time
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.config import Settings
from backend.app.domain.recognition import RecognitionPlan
from backend.app.providers import openai_grader
from backend.app.services import exam_trial
from backend.app.services import workflow as flow
from backend.app.services.recognition import private_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--document", type=UUID, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--cap", type=Decimal, required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--authorize-paid-material", action="store_true", required=True)
    args = parser.parse_args()
    settings = Settings(
        llm_provider="openai",
        live_api_enabled=True,
        vision_transcription_enabled=True,
        run_budget_usd=args.cap,
        monthly_budget_usd=args.cap,
    )
    if settings.app_env != "development" or not settings.dev_auth_enabled:
        parser.error("This trial requires the local instructor workspace")
    if args.plan.stat().st_size > 2 * 1024**2:
        parser.error("Region plan exceeds the input limit")
    plan = RecognitionPlan.model_validate_json(args.plan.read_text())
    flow.get_settings = lambda: settings
    factory = openai_grader.build_client

    def recorded_client(configuration):
        client = factory(configuration)
        create = client.responses.create

        def record(**kwargs):
            response = create(**kwargs)
            directory = args.output / "provider-responses"
            directory.mkdir(mode=0o700, exist_ok=True)
            private_file(directory / f"{uuid4()}.json", response.model_dump_json().encode())
            return response

        client.responses.create = record
        return client

    openai_grader.build_client = recorded_client
    engine = create_engine(settings.database_url.get_secret_value())
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    start = time.monotonic()
    try:
        with Session(engine) as session:
            report = exam_trial.execute(
                session,
                actor,
                args.document,
                plan,
                cap=args.cap,
                token=args.token,
                directory=args.output,
                settings=settings,
            )
        print(
            json.dumps(
                {
                    "trial_id": report["trial_id"],
                    "readings": len(report["readings"]),
                    "questions": len(report["grades"]),
                    "official_grade": False,
                    "human_verified": False,
                    "output": str(args.output),
                    "elapsed_seconds": round(time.monotonic() - start, 3),
                    "budget_exposure_usd": report["workspace_budget_exposure_usd"],
                }
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
