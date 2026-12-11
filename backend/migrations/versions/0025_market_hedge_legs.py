"""A live leg's market hedge

market_hedge (kalshi_trades, polymarket_trades): when the market hedge sent this leg again at
market (live_orders.hedge_at_market), what was sent, what filled, at what price and limit, and the
platform's answer. The leg's own quantity, price and fee already take the hedge in.

Revision ID: 0025
Revises: 0024
Created: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

TABLES = ("kalshi_trades", "polymarket_trades")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("market_hedge", JSONB(), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, "market_hedge")
