import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm.exc import StaleDataError

from backend.app.api.backups import router as backup_router
from backend.app.api.cost_reports import router as cost_router
from backend.app.api.documents import router as document_router
from backend.app.api.grading_queue import router as grading_router
from backend.app.api.intake import router as intake_router
from backend.app.api.recognition import router as recognition_router
from backend.app.api.routes import router
from backend.app.api.rubric_imports import router as rubric_import_router
from backend.app.api.transcriptions import router as transcription_router
from backend.app.config import get_settings
from backend.app.db import get_engine
from backend.app.grading_worker import run as run_grading_worker
from backend.app.intake_worker import run as run_intake_worker
from backend.app.recognition_worker import run as run_recognition_worker
from backend.app.services.workflow import WorkflowError


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    stop = Event()
    worker = None
    if settings.intake_worker_enabled:
        worker = Thread(target=run_intake_worker, args=(get_engine(), settings, stop), daemon=True)
        worker.start()
    grading_worker = None
    if settings.grading_worker_enabled:
        grading_worker = Thread(
            target=run_grading_worker, args=(get_engine(), settings, stop), daemon=True
        )
        grading_worker.start()
    app.state.grading_worker = grading_worker
    app.state.intake_worker = worker
    recognition_worker = None
    if (
        settings.live_api_enabled
        and settings.vision_transcription_enabled
        and not settings.recovery_read_only
    ):
        recognition_worker = Thread(
            target=run_recognition_worker, args=(get_engine(), settings, stop), daemon=True
        )
        recognition_worker.start()
    app.state.recognition_worker = recognition_worker
    try:
        yield
    finally:
        stop.set()
        if worker:
            await asyncio.to_thread(worker.join, settings.pdf_timeout_seconds + 5)
        if grading_worker:
            await asyncio.to_thread(grading_worker.join, 5)
        if recognition_worker:
            await asyncio.to_thread(recognition_worker.join, 5)


app = FastAPI(title="AdaptiveGrade", version="0.2.0", lifespan=lifespan)
app.include_router(router)
app.include_router(backup_router)
app.include_router(cost_router)
app.include_router(document_router)
app.include_router(intake_router)
app.include_router(grading_router)
app.include_router(transcription_router)
app.include_router(rubric_import_router)
app.include_router(recognition_router)


@app.middleware("http")
async def request_id(request: Request, call_next):
    if get_settings().recovery_read_only and request.method not in {"GET", "HEAD", "OPTIONS"}:
        return JSONResponse(
            status_code=409,
            content={
                "detail": "This recovery copy is read-only; the original workspace is unchanged"
            },
            headers={"Cache-Control": "private, no-store"},
        )
    response = await call_next(request)
    response.headers["X-Request-ID"] = str(uuid4())
    if any(
        part in request.url.path
        for part in (
            "/intake-",
            "/grading-",
            "/recognition-",
            "/automatic-exams",
            "/source-images",
            "/source-corrections",
            "/runs",
            "/local-backups",
            "/testing/costs",
            "/costs",
        )
    ):
        response.headers["Cache-Control"] = "private, no-store"
    return response


@app.exception_handler(WorkflowError)
async def workflow_error(_request, exc: WorkflowError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


@app.exception_handler(ValueError)
async def invalid_data(_request, exc: ValueError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(IntegrityError)
@app.exception_handler(StaleDataError)
async def conflicting_write(_request, _exc):
    return JSONResponse(status_code=409, content={"detail": "Conflicting write; reload and retry"})


@app.get("/health")
def health() -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "milestone": 2,
        "stage": "local_backup_restore",
        "recovery_read_only": settings.recovery_read_only,
        "recovery_copy_id": str(settings.recovery_copy_id) if settings.recovery_copy_id else None,
        "grading_worker_enabled": settings.grading_worker_enabled,
        "grading_worker_running": bool(
            getattr(app.state, "grading_worker", None) and app.state.grading_worker.is_alive()
        ),
        "intake_worker_enabled": settings.intake_worker_enabled,
        "intake_worker_running": bool(
            getattr(app.state, "intake_worker", None) and app.state.intake_worker.is_alive()
        ),
        "provider": settings.llm_provider,
        "live_api_enabled": settings.live_api_enabled,
        "vision_transcription_enabled": settings.vision_transcription_enabled,
        "recognition_worker_running": bool(
            getattr(app.state, "recognition_worker", None)
            and app.state.recognition_worker.is_alive()
        ),
    }


@app.get("/health/ready")
def readiness():
    try:
        with get_engine().connect() as connection:
            root = Path(__file__).resolve().parents[2]
            config = Config(str(root / "alembic.ini"))
            config.set_main_option("script_location", str(root / "backend/migrations"))
            expected = set(ScriptDirectory.from_config(config).get_heads())
            actual = set(MigrationContext.configure(connection).get_current_heads())
            if actual != expected:
                return JSONResponse(status_code=503, content={"status": "not_ready"})
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "not_ready"})
    return {"status": "ready"}
