"""The database connection (SQLAlchemy, from DATABASE_URL) and migrations (Alembic)."""

import functools
import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine

log = logging.getLogger(__name__)

BACKEND = Path(__file__).resolve().parents[1]  # backend/ locally, /app in Docker


def use_dev_database() -> None:
    """Locally, use DATABASE_URL_DEV (backend/.env) when DATABASE_URL isn't set. Never the prod
    database (DATABASE_URL_PROD): that's only for scripts that copy data to it on purpose. On
    Render, DATABASE_URL is set in the service's Environment settings."""
    if not os.environ.get("RENDER") and not os.environ.get("DATABASE_URL", "").strip():
        dev = os.environ.get("DATABASE_URL_DEV", "").strip()
        if dev:
            os.environ["DATABASE_URL"] = dev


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
