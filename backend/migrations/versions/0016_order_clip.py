"""orders.clip_quantity: a reload order's clip

Only this many of the order's contracts work at a time; once a clip fills (and, for a live order,
both platforms have filled every leg of it), the next goes up at the same limit, until the order's
quantity has filled (app/paper_trading.py). Null: all of it works at once.

Revision ID: 0016
Revises: 0015
Created: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("clip_quantity", sa.Numeric(16, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("orders", "clip_quantity")
