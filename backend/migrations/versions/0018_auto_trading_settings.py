"""auto_trading_settings and orders.auto: the auto trader's settings are global, not per market

One row of settings (contracts a trade, the edge in dollars wanted beyond both platforms' fees,
and which markets: the most traded, above a volume) replaces 0017's rule per market. Orders the
auto trader places are marked, so its P/L can be told apart (app/auto_trader.py).

Revision ID: 0018
Revises: 0017
Created: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("auto_trading_rules")
    op.create_table(
        "auto_trading_settings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("quantity", sa.Integer, nullable=False, server_default="0"),
        sa.Column("edge", sa.Numeric(6, 4), nullable=False, server_default="0.01"),
        sa.Column("min_volume", sa.Numeric(16, 2), nullable=False, server_default="0"),
        sa.Column("top", sa.Integer, nullable=False, server_default="25"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column("orders", sa.Column("auto", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("orders", "auto")
    op.drop_table("auto_trading_settings")
    op.create_table(
        "auto_trading_rules",
        sa.Column("symbol", sa.Text, primary_key=True),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("quantity", sa.Integer, nullable=False, server_default="0"),
        sa.Column("edge_cents", sa.Numeric(6, 2), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
