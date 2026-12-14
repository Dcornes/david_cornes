"""Outright orders sent from the trading screen's outright ladder (trading/outright.py)

outright_orders: one row per limit order on one platform (Kalshi or Polymarket US), live only. A
row with a trade_id is that unhedged trade's hedge (its fills are recorded on the trade); without
one it's an outright trade of its own, listed on the Trades tab.

Revision ID: 0044
Revises: 0043
Created: 2026-12-14
"""

from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS outright_orders (
            id bigserial PRIMARY KEY,
            order_id text,
            platform text NOT NULL,
            symbol text NOT NULL,
            market text NOT NULL,
            is_yes boolean NOT NULL DEFAULT true,
            action text NOT NULL,
            price numeric(6,4) NOT NULL,
            quantity numeric(12,2) NOT NULL,
            filled numeric(12,2) NOT NULL DEFAULT 0,
            avg_price numeric(8,6),
            fees numeric(12,6) NOT NULL DEFAULT 0,
            status text NOT NULL,
            trade_id text,
            message text,
            placed_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS outright_orders_placed ON outright_orders (placed_at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS outright_orders")
