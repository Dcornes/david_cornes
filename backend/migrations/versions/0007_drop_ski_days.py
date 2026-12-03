"""Drop ski_days: the ski days analysed from Strava, which the site no longer uses

Ski days come from GPX files recorded with Slopes instead (gpx_days, migration 0005). Strava
isn't used any more, so the days analysed from it are deleted with the table. Downgrading
recreates the table empty: the deleted rows can't be brought back.

Revision ID: 0007
Revises: 0006
Created: 2026-12-03
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ski_days")


def downgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS ski_days (
            activity_id bigint PRIMARY KEY,
            resort text,
            rides jsonb NOT NULL,
            laps jsonb NOT NULL,
            analysed_at timestamptz NOT NULL DEFAULT now(),
            start_date date,
            runs jsonb,
            heat jsonb
        )
    """)
