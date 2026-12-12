"""How the auto trader ranks its markets

rank_by (auto_trading_settings): "total", its markets by Kalshi's total volume (as before), or "5m",
by both platforms' contracts traded in the last 5 minutes (trading/trade_volume.py).

Revision ID: 0027
Revises: 0026
Created: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_trading_settings", sa.Column("rank_by", sa.Text(), nullable=False, server_default="total"))


def downgrade() -> None:
    op.drop_column("auto_trading_settings", "rank_by")
