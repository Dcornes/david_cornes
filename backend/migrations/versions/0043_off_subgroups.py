"""Leagues switched off on the settings tab (trading/auto_trader.py, Options.off_subgroups)

auto_trading_settings.off_subgroups: the subgroups (football.nfl, soccer.epl, ...) whose markets
aren't traded though their instrument group is on. group_options may now also hold "btc" (Bitcoin's
three groups together) and each subgroup's own values.

Revision ID: 0043
Revises: 0042
Created: 2026-12-14
"""

from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings ADD COLUMN IF NOT EXISTS off_subgroups text[] NOT NULL DEFAULT '{}'")


def downgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings DROP COLUMN IF EXISTS off_subgroups")
