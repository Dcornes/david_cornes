"""chicago_crashes, chicago_potholes, chicago_sync: Chicago's crashes and pothole complaints, kept for good

For the /chicago page (app/chicago_roads.py): police-reported crashes and 311 pothole complaints
from the City of Chicago Data Portal, only the columns the page uses. chicago_sync keeps where each
dataset's sync got to (the portal's :updated_at and :id of the last row saved), so after the first
load only added or changed rows are fetched.

The expression index on the complaints' grid cells (500 per degree) is what finds complaints near
a crash; its expressions must match the query's exactly.

Revision ID: 0009
Revises: 0008
Created: 2026-12-06
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chicago_crashes",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("crashed_at", sa.DateTime(), nullable=False),
        sa.Column("lat", sa.REAL()),
        sa.Column("lon", sa.REAL()),
        sa.Column("ward", sa.SmallInteger()),
        sa.Column("injury", sa.SmallInteger(), nullable=False),
        sa.Column("defect", sa.SmallInteger(), nullable=False),
    )
    op.create_index("chicago_crashes_crashed_at", "chicago_crashes", ["crashed_at"])
    op.create_table(
        "chicago_potholes",
        sa.Column("sr_number", sa.Text(), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("closed_at", sa.DateTime()),
        sa.Column("open", sa.Boolean(), nullable=False),
        sa.Column("lat", sa.REAL()),
        sa.Column("lon", sa.REAL()),
        sa.Column("ward", sa.SmallInteger()),
    )
    op.create_index("chicago_potholes_created_at", "chicago_potholes", ["created_at"])
    op.execute(
        "CREATE INDEX chicago_potholes_cell ON chicago_potholes "
        "((floor(lat * 500)::integer), (floor(lon * 500)::integer), created_at)"
    )
    op.create_table(
        "chicago_sync",
        sa.Column("dataset", sa.Text(), primary_key=True),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.Column("row_id", sa.Text(), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("chicago_sync")
    op.drop_table("chicago_potholes")
    op.drop_table("chicago_crashes")
    op.execute("DELETE FROM cache_entries WHERE key = 'chicago_wards'")
