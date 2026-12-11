"""The settings tab's order type for the auto trader, and its resting-order settings

order_type: "ioc" (take both platforms at once, immediate-or-cancel) or "rest" (rest a post-only
order on Polymarket priced off Kalshi, and hedge each fill on Kalshi at once: app/resting.py).
rest_edge_cents: the profit a resting order is priced for beyond Kalshi's taker fee.
worst_hedge_cents: how much worse than the Kalshi price a quote was priced against its hedge may fill.
unhedged_cap: the most contracts left unhedged (hedges that failed) before the auto trader stops (0: the first stops it).
rest_markets: markets with resting orders at once, at most. min_rest_ms: the least time an order
rests before it's moved to a better price. settle_stop_seconds: no resting orders this close to a
market's settlement (Bitcoin's).

Revision ID: 0022
Revises: 0021
Created: 2026-12-10
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

COLUMNS = (
    ("order_type", sa.Text(), "ioc"),
    ("rest_edge_cents", sa.Numeric(5, 2), "3"),
    ("worst_hedge_cents", sa.Numeric(5, 2), "2"),
    ("unhedged_cap", sa.Integer(), "0"),
    ("rest_markets", sa.Integer(), "3"),
    ("min_rest_ms", sa.Integer(), "2000"),
    ("settle_stop_seconds", sa.Integer(), "60"),
)


def upgrade() -> None:
    for name, kind, default in COLUMNS:
        op.add_column("auto_trading_settings", sa.Column(name, kind, nullable=False, server_default=default))


def downgrade() -> None:
    for name, _, _ in reversed(COLUMNS):
        op.drop_column("auto_trading_settings", name)
