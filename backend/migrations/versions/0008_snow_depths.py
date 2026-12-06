"""snow_depths: snow stations' daily snow depth, kept for good

The ski page's season chart (app/snow_seasons.py) used to keep 6 seasons of SNOTEL readings as one
cache entry per resort, fetched again in full whenever it was 6 hours old. Past days don't change,
so each reading is now a row here and only the newest days are asked for. The old cache entries
are deleted; the readings are fetched once more to fill this table.

Revision ID: 0008
Revises: 0007
Created: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "snow_depths",
        sa.Column("station", sa.Text(), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("depth_in", sa.REAL(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.execute("DELETE FROM cache_entries WHERE key LIKE 'snow\\_seasons:%'")


def downgrade() -> None:
    op.drop_table("snow_depths")
