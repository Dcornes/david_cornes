"""The settings tab's "Skip risky prices" for the auto trader

fast_move_cents: skip a contract while either platform's mid has moved this many cents or more
within fast_seconds (a fast market: the edge is likely one side's quote lagging, gone before an
order arrives). max_past_cents: skip a book more than this many cents past the threshold. Null:
that check is off (the default).

Revision ID: 0021
Revises: 0020
Created: 2026-12-10
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings", sa.Column("fast_move_cents", sa.Numeric(5, 2), nullable=True))
    op.add_column("auto_trading_settings", sa.Column("fast_seconds", sa.Numeric(5, 2), nullable=False, server_default="2"))
    op.add_column("auto_trading_settings", sa.Column("max_past_cents", sa.Numeric(5, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "max_past_cents")
    op.drop_column("auto_trading_settings", "fast_seconds")
    op.drop_column("auto_trading_settings", "fast_move_cents")
