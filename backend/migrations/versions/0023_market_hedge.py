"""The settings tab's market hedge

market_hedge: when one live leg fills and the other doesn't right away, cancel the other if it may
still be working, then send it again at market for what's missing (live_orders.hedge_at_market).

Revision ID: 0023
Revises: 0022
Created: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings", sa.Column("market_hedge", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "market_hedge")
