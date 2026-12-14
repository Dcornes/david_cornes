"""Paper outright orders (trading/outright.py): order entry's outright mode works in paper too

outright_orders.paper: true for an order filled against the books on show (nothing sent to a platform).

Revision ID: 0047
Revises: 0046
Created: 2026-12-14
"""

from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE outright_orders ADD COLUMN IF NOT EXISTS paper boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE outright_orders DROP COLUMN IF EXISTS paper")
