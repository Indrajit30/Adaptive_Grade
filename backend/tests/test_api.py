from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import backend.app.main as main
from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.main import app
from backend.app.seed import COURSE_ID, seed


def test_liveness_offline():
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["live_api_enabled"] is False


def test_course_routes_authorize(session):
    seed(session)
    settings = get_settings()
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_actor] = lambda: Actor(
        settings.dev_tenant_id, settings.dev_user_id
    )
    try:
        with TestClient(app) as client:
            assert client.get(f"/api/v1/courses/{COURSE_ID}").status_code == 200
            assert len(client.get("/api/v1/courses").json()) == 1
            app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), settings.dev_user_id)
            assert client.get(f"/api/v1/courses/{COURSE_ID}").status_code == 404
            assert client.get("/api/v1/courses").json() == []
    finally:
        app.dependency_overrides.clear()


def test_missing_demo_user_returns_401(session):
    app.dependency_overrides[get_session] = lambda: session
    try:
        with TestClient(app) as client:
            assert client.get("/api/v1/courses").status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_fresh_migrated_database_seed_and_readiness(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'fresh.db'}"
    config = Config("alembic.ini")
    config.attributes["database_url"] = url
    engine = create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    monkeypatch.setattr(main, "get_engine", lambda: engine)
    try:
        with TestClient(app) as client:
            assert client.get("/health/ready").status_code == 503
        command.upgrade(config, "head")
        with Session(engine) as session:
            seed(session)
            app.dependency_overrides[get_session] = lambda: session
            with TestClient(app) as client:
                assert client.get("/health/ready").status_code == 200
                assert (
                    client.get("/api/v1/courses").json()[0]["title"] == "Synthetic Statistics 101"
                )
                with engine.begin() as connection:
                    connection.execute(text("UPDATE alembic_version SET version_num = 'stale'"))
                assert client.get("/health/ready").status_code == 503
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_embedded_intake_worker_lifecycle(monkeypatch):
    from threading import Event

    started = Event()
    stopped = Event()
    settings = get_settings().model_copy(update={"intake_worker_enabled": True})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "get_engine", lambda: object())

    def worker(_engine, _settings, stop):
        started.set()
        stop.wait(5)
        stopped.set()

    monkeypatch.setattr(main, "run_intake_worker", worker)
    with TestClient(app) as client:
        assert started.wait(1)
        state = client.get("/health").json()
        assert state["intake_worker_running"] and state["intake_worker_enabled"]
        assert not state["live_api_enabled"]
    assert stopped.is_set()
    assert not app.state.intake_worker.is_alive()


def test_embedded_grading_worker_lifecycle(monkeypatch):
    from threading import Event

    started, stopped = Event(), Event()
    settings = get_settings().model_copy(update={"grading_worker_enabled": True})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "get_engine", lambda: object())

    def worker(_engine, _settings, stop):
        started.set()
        stop.wait(5)
        stopped.set()

    monkeypatch.setattr(main, "run_grading_worker", worker)
    with TestClient(app) as client:
        assert started.wait(1)
        state = client.get("/health").json()
        assert state["grading_worker_enabled"] and state["grading_worker_running"]
        assert not state["live_api_enabled"] and not state["vision_transcription_enabled"]
    assert stopped.is_set() and not app.state.grading_worker.is_alive()
