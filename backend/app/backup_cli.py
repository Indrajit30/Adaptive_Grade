"""Local backup/verification and read-only recovery inspection."""

import argparse
import json
import os
import sys
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.config import get_settings
from backend.app.db import get_engine
from backend.app.services import backups
from backend.app.services.backup_archive import ROOT
from backend.app.services.workflow import WorkflowError


def preview_environment(url, storage, identifier, *, editable=False):
    return {
        "DATABASE_URL": url.render_as_string(hide_password=False),
        "STORAGE_ROOT": str(storage),
        "RECOVERY_COPY_ID": str(identifier),
        "RECOVERY_READ_ONLY": "false" if editable else "true",
        "LLM_PROVIDER": "fake",
        "LIVE_API_ENABLED": "false",
        "VISION_TRANSCRIPTION_ENABLED": "false",
        "INTAKE_WORKER_ENABLED": "true" if editable else "false",
        "GRADING_WORKER_ENABLED": "true" if editable else "false",
    }


def main():
    parser = argparse.ArgumentParser(description="Back up or inspect a local recovery copy")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("create")
    verify = sub.add_parser("verify")
    verify.add_argument("backup_id", type=UUID)
    restore = sub.add_parser("restore-copy")
    restore.add_argument("backup_id", type=UUID)
    preview = sub.add_parser("recovery-serve")
    preview.add_argument("--copy-id", type=UUID, default=os.environ.get("COPY"))
    preview.add_argument("--port", type=int, default=8001)
    preview.add_argument("--edit-copy", action="store_true")
    preview.add_argument("--confirm-copy", type=UUID)
    args = parser.parse_args()
    settings, engine = get_settings(), get_engine()
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    try:
        if args.command == "recovery-serve":
            if args.copy_id is None or not 1024 <= args.port <= 65535:
                raise WorkflowError(422, "Supply COPY=<recovery UUID> and a local port above 1023")
            if args.edit_copy and args.confirm_copy != args.copy_id:
                raise WorkflowError(
                    422, "Repeat the recovery copy ID with --confirm-copy before enabling edits"
                )
            backups.configured_owner(settings, actor)
            url, storage = backups.recovery_target(engine, settings, actor, args.copy_id)
            frontend = ROOT / "frontend/dist"
            if not frontend.is_dir():
                raise WorkflowError(
                    409, "Build the frontend with make frontend-check before inspection"
                )
            engine.dispose()
            # Environment values remain in this process only; never write/print credentials.
            os.environ.update(
                preview_environment(url, storage, args.copy_id, editable=args.edit_copy)
            )
            get_settings.cache_clear()
            get_engine.cache_clear()
            import uvicorn
            from fastapi.staticfiles import StaticFiles

            from backend.app.main import app

            app.mount("/", StaticFiles(directory=frontend, html=True), name="recovery-inspection")
            uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
            return
        with Session(engine) as session:
            backups.authorize(session, settings, actor)
        if args.command == "create":
            result = backups.create(engine, settings, actor, str(uuid4()))
        elif args.command == "verify":
            result = backups.verify(settings, actor, args.backup_id)
        else:
            result = backups.restore_copy(engine, settings, actor, args.backup_id, str(uuid4()))
        print(json.dumps(result))
    except WorkflowError as exc:
        print(exc.message, file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
