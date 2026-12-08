"""kalshi_trades.latency_ms and polymarket_trades.latency_ms: how long a live leg took

From the fill being seen on the trading screen to the platform answering the leg's order, in
milliseconds (null for paper legs and those from before this). The trading screen's analytics show
which hedges were slow (app/live_orders.py).

Revision ID: 0015
Revises: 0014
Created: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("kalshi_trades", "polymarket_trades"):
        op.add_column(table, sa.Column("latency_ms", sa.Integer(), nullable=True))


def downgrade() -> None:
    for table in ("kalshi_trades", "polymarket_trades"):
        op.drop_column(table, "latency_ms")
