from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from backend.app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    url = get_settings().database_url.get_secret_value()
    options = {"connect_timeout": 3} if url.startswith("postgresql") else {}
    if get_settings().recovery_read_only and url.startswith("postgresql"):
        options["options"] = "-c default_transaction_read_only=on"
    return create_engine(url, pool_pre_ping=True, connect_args=options)


def get_session() -> Generator[Session, None, None]:
    with Session(get_engine()) as session:
        yield session
