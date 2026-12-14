"""The fast-market pause (trading/auto_trader.py, FastPauses)

auto_trading_settings.fast_pause_seconds: a market that moved fast (fast_move_cents within
fast_seconds) is sat out this many seconds after its last fast move, then traded and quoted again.
0: as soon as the move has left the window.

Revision ID: 0041
Revises: 0040
Created: 2026-12-14
"""

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings ADD COLUMN IF NOT EXISTS fast_pause_seconds numeric(6, 1) NOT NULL DEFAULT 0")


def downgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings DROP COLUMN IF EXISTS fast_pause_seconds")
