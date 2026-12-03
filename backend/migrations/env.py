"""Runs migrations against DATABASE_URL, with the models as the target for autogenerate."""

from pathlib import Path

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import create_engine

from app.db import database_url, use_dev_database
from app.models import Base

# Run by hand (alembic upgrade head), the dev database from backend/.env; never DATABASE_URL_PROD.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
use_dev_database()

config = context.config
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Print the SQL instead of running it (alembic upgrade head --sql)."""
    context.configure(url=database_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = database_url()
    if url is None:
        raise RuntimeError("DATABASE_URL isn't set")
    connectable = create_engine(url)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
