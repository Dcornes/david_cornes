"""trading_adjustments: money added to or taken from the trading screen's paper accounts

Each row is a platform, an amount in dollars (below zero: taken out) and when. Only those since the
latest reset (trading_resets) are read back into the paper accounts (app/order_store.py).

Revision ID: 0013
Revises: 0012
Created: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trading_adjustments",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("platform", sa.Text, nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("adjusted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("trading_adjustments")
