"""The kinds of market each instrument group leaves out (the settings tab's dropdown on a group's name)

auto_trading_settings.off_types: {group: [market type, ...]} switched off (auto_trader.MARKET_TYPES).
None or {}: every kind on.

Revision ID: 0035
Revises: 0034
Created: 2026-12-13
"""

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings ADD COLUMN IF NOT EXISTS off_types jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings DROP COLUMN IF EXISTS off_types")
