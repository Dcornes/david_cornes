"""The market hedge's worst price

market_hedge_cents: a market hedge fills no worse than this many cents past the price seen for the
leg it hedges (live_orders.market_limit); null: no cap (99¢ to buy, 1¢ to sell).

Revision ID: 0024
Revises: 0023
Created: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings", sa.Column("market_hedge_cents", sa.Numeric(5, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "market_hedge_cents")
