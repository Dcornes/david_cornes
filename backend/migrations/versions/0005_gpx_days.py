"""gpx_days: ski days analysed from GPX files (recorded with Slopes), one row per file

Kept apart from ski_days, which holds the days analysed from Strava. Like those, a row has what
the site uses (the resort, lift rides, laps, runs skied, a 10 m heat grid and the date), not the
GPS points. file_hash (SHA-256 of the file) means a file is only analysed again if it changes.
Filled by lift_vertical.gpx_days (the backend imports new files when SKI_PAGE=live).

Revision ID: 0005
Revises: 0004
Created: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "gpx_days",
        sa.Column("file_hash", sa.Text(), primary_key=True),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("resort", sa.Text(), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("rides", JSONB(), nullable=False),
        sa.Column("laps", JSONB(), nullable=False),
        sa.Column("runs", JSONB(), nullable=True),
        sa.Column("heat", JSONB(), nullable=True),
        sa.Column("points", sa.Integer(), nullable=False),
        sa.Column("analysed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("gpx_days")
