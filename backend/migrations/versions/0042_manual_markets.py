"""The auto trader's markets ticked by hand (trading/auto_trader.py, Settings.manual)

auto_trading_settings.manual_symbols: the markets ticked on the auto trader tab, traded when its
markets are picked by hand (rank_by "manual"); rank_by may now also be "volatility".

Revision ID: 0042
Revises: 0041
Created: 2026-12-14
"""

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings ADD COLUMN IF NOT EXISTS manual_symbols text[] NOT NULL DEFAULT '{}'")


def downgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings DROP COLUMN IF EXISTS manual_symbols")
