"""auto_trading_rules: the trading screen's auto trader, a rule per market

Whether the auto trader may trade the market, how many contracts a trade, and the edge (cents)
wanted beyond both platforms' fees before it does (app/auto_trader.py).

Revision ID: 0017
Revises: 0016
Created: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auto_trading_rules",
        sa.Column("symbol", sa.Text, primary_key=True),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("quantity", sa.Integer, nullable=False, server_default="0"),
        sa.Column("edge_cents", sa.Numeric(6, 2), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("auto_trading_rules")
