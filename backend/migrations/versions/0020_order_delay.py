"""The trading screen's settings tab (paper latency, the live cushion) and orders.delay_ms

The trading screen's "Paper latency" switch holds each new paper order back (the page's and the auto
trader's) before it reaches the paper book, so it fills against the prices when a real order would
reach the exchange. Each order keeps the wait it had, so its fills can show it. Null: not held back
(and every live order). The live cushion (auto_trading_settings.live_cushion_cents): how much worse
than the price seen each live leg may fill; null: LIVE_CUSHION_CENTS, or 2.

Revision ID: 0020
Revises: 0019
Created: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("delay_ms", sa.Integer, nullable=True))
    op.add_column("auto_trading_settings", sa.Column("paper_delay_on", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("auto_trading_settings", sa.Column("paper_delay_ms", sa.Integer, nullable=False, server_default="250"))
    op.add_column("auto_trading_settings", sa.Column("live_cushion_cents", sa.Numeric(4, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "live_cushion_cents")
    op.drop_column("auto_trading_settings", "paper_delay_ms")
    op.drop_column("auto_trading_settings", "paper_delay_on")
    op.drop_column("orders", "delay_ms")
