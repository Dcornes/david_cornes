"""orders.arrival_price: the spread book's best price to trade against when an order was placed

The ask for a buy, the bid for a sell (null if there wasn't one, and for orders from before this).
The trading screen's analytics measure each fill's slippage from it (app/order_store.py).

Revision ID: 0014
Revises: 0013
Created: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("arrival_price", sa.Numeric(10, 4), nullable=True))


def downgrade() -> None:
    op.drop_column("orders", "arrival_price")
