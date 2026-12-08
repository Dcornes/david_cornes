"""chicago_vehicles: rideshare, taxi, commercial and CTA vehicles in Chicago's crashes

For the /chicago page's vehicle filter (app/chicago_roads.py): from the portal's Traffic Crashes -
Vehicles, only moving vehicles in those groups (a few percent of all vehicles), with their crash.
chicago_sync.complete says a dataset's first load is done: the vehicles' first load asks only for
those groups, and after it every changed vehicle is asked for, so one that leaves a group is deleted.

Revision ID: 0010
Revises: 0009
Created: 2026-12-06
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chicago_vehicles",
        sa.Column("unit_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("crash_id", sa.BigInteger(), nullable=False),
        sa.Column("vehicle_group", sa.SmallInteger(), nullable=False),
    )
    op.create_index("chicago_vehicles_crash_id", "chicago_vehicles", ["crash_id"])
    op.add_column("chicago_sync", sa.Column("complete", sa.Boolean(), nullable=False, server_default=sa.false()))
    # The crashes and complaints were loaded in full already (their first load asks for everything).
    op.execute("UPDATE chicago_sync SET complete = true")


def downgrade() -> None:
    op.drop_column("chicago_sync", "complete")
    op.drop_table("chicago_vehicles")
