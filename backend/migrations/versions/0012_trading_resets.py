"""trading_resets: when the trading screen's paper accounts were reset

Each reset (the screen's "Reset paper" button) is a row with its time. Paper orders and fills from
before the latest reset stay in orders and trades, but aren't read back into the paper accounts
when the server starts (app/order_store.py). Live orders and fills are never affected.

Revision ID: 0012
Revises: 0011
Created: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trading_resets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("reset_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("trading_resets")
