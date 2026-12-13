"""The auto trader's price range

min_bid_cents and max_ask_cents (auto_trading_settings): it only trades, picks and rests orders on
markets where every platform's best YES bid is at least min_bid_cents and its best ask at most
max_ask_cents, in cents; null: no bound. skip_mid_from_cents to skip_mid_to_cents: a middle band
of mids it skips; null: off.

Revision ID: 0031
Revises: 0030
Created: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings", sa.Column("min_bid_cents", sa.Numeric(5, 2)))
    op.add_column("auto_trading_settings", sa.Column("max_ask_cents", sa.Numeric(5, 2)))
    op.add_column("auto_trading_settings", sa.Column("skip_mid_from_cents", sa.Numeric(5, 2)))
    op.add_column("auto_trading_settings", sa.Column("skip_mid_to_cents", sa.Numeric(5, 2)))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "skip_mid_to_cents")
    op.drop_column("auto_trading_settings", "skip_mid_from_cents")
    op.drop_column("auto_trading_settings", "max_ask_cents")
    op.drop_column("auto_trading_settings", "min_bid_cents")
