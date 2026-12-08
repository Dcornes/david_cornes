"""trading_settlements: finished markets paid out (or written off) in the paper accounts

When a market the paper accounts hold finalizes on Kalshi, every paper position in it is closed
at its result (YES pays $1, NO pays nothing) and noted here, so the accounts read back the same
after a restart (app/paper_trading.py, app/order_store.py). Like trading_adjustments, only rows
since the paper accounts' latest reset count.

Revision ID: 0019
Revises: 0018
Created: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trading_settlements",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("symbol", sa.Text, nullable=False),
        sa.Column("ticker", sa.Text, nullable=False),
        sa.Column("value", sa.Numeric(6, 4), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("trading_settlements")
