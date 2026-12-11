"""The instrument groups the auto trader is active in, and the resting hold

instrument_groups (auto_trading_settings): the settings tab's groups (auto_trader.INSTRUMENT_GROUPS:
football, basketball, soccer, btc_daily, btc_hourly, btc_15m) the auto trader trades. NULL: never set, so all.
rest_hold_cents (auto_trading_settings): a resting order on Polymarket stays put until Kalshi moves
more than this many cents from the price it was priced against (app/resting.py). NULL: off.

Revision ID: 0026
Revises: 0025
Created: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings", sa.Column("instrument_groups", ARRAY(sa.Text()), nullable=True))
    op.add_column("auto_trading_settings", sa.Column("rest_hold_cents", sa.Numeric(5, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "rest_hold_cents")
    op.drop_column("auto_trading_settings", "instrument_groups")
