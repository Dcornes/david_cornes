"""A resting order's hedge steps worse on each try

hedge_step_cents (auto_trading_settings): a resting order's hedge on Kalshi is tried at its worst-hedge
limit, then this many cents worse on each try after (live_orders.hedge_kalshi); with the market hedge
on, what's still missing after the last try is sent at market.

Revision ID: 0028
Revises: 0027
Created: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings",
                  sa.Column("hedge_step_cents", sa.Numeric(5, 2), nullable=False, server_default="2"))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "hedge_step_cents")
