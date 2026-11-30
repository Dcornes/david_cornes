"""The database connection (SQLAlchemy, from DATABASE_URL) and migrations (Alembic)."""

import functools
import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine

log = logging.getLogger(__name__)

BACKEND = Path(__file__).resolve().parents[1]  # backend/ locally, /app in Docker


def database_url() -> str | None:
    """DATABASE_URL in SQLAlchemy's form (with the psycopg driver), or None if it isn't set."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return None
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


@functools.cache
def engine() -> Engine | None:
    url = database_url()
    return create_engine(url, pool_pre_ping=True, pool_size=2, max_overflow=2) if url else None


def migrate() -> None:
    """Bring the database up to the newest migration (backend/migrations/versions). Blocks; safe
    to run on every start (migrations already applied are skipped)."""
    if database_url() is None:
        return
    from alembic import command
    from alembic.config import Config

    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "migrations"))
    command.upgrade(config, "head")
