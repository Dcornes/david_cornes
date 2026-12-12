"""The settings each order was placed under

trading_strategies: a row for each set of the auto trader tab's settings and the settings tab's,
added when either is saved (or the server starts) and differs from the latest. orders.strategy_id:
the row in force when the order was placed (trading/order_store.py). Orders from before have none.

Revision ID: 0029
Revises: 0028
Created: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trading_strategies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("settings", JSONB(), nullable=False),
        sa.Column("options", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column("orders", sa.Column("strategy_id", sa.Integer(), sa.ForeignKey("trading_strategies.id"), nullable=True))
    op.create_index("ix_orders_strategy_id", "orders", ["strategy_id"])


def downgrade() -> None:
    op.drop_index("ix_orders_strategy_id", table_name="orders")
    op.drop_column("orders", "strategy_id")
    op.drop_table("trading_strategies")
