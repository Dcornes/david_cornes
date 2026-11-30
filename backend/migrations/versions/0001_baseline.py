"""Baseline: the tables as they were before migrations (from lifts/lift_vertical/day_store.py)

Written to be safe on the existing database: nothing here changes a table that's already there.

Revision ID: 0001
Revises:
Created: 2026-11-29
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Analysed Strava ski days (rides and laps, and per-day runs and heat).
    op.execute("""
        CREATE TABLE IF NOT EXISTS ski_days (
            activity_id bigint PRIMARY KEY,
            resort text,
            rides jsonb NOT NULL,
            laps jsonb NOT NULL,
            analysed_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("ALTER TABLE ski_days ADD COLUMN IF NOT EXISTS start_date date")
    op.execute("ALTER TABLE ski_days ADD COLUMN IF NOT EXISTS runs jsonb")
    op.execute("ALTER TABLE ski_days ADD COLUMN IF NOT EXISTS heat jsonb")
    # New snow per resort and day, measured over a window of hours.
    op.execute("""
        CREATE TABLE IF NOT EXISTS snow_days (
            resort text NOT NULL,
            day date NOT NULL,
            window_hours int NOT NULL,
            new_snow_in real,
            station text NOT NULL,
            fetched_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (resort, day, window_hours)
        )
    """)
    # Cached responses from other sites (snow report, Lift Blog data).
    op.execute("""
        CREATE TABLE IF NOT EXISTS cache_entries (
            key text PRIMARY KEY,
            data jsonb NOT NULL,
            saved_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    pass  # these tables hold the site's data; going back doesn't drop them
