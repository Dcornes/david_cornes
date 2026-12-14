"""The live resting orders this server placed and hasn't seen end (trading/rest_log.py)

resting_open: a row per live resting order once Polymarket accepts it, deleted when it's done. After a
restart (a hard stop skips cancelling them on exit), an open order on Polymarket with a row here is one
of the bot's own, left behind: it's cancelled (resting_orders.sweep_orphans). Orders placed by hand on
Polymarket have no row and are left alone.

Revision ID: 0039
Revises: 0038
Created: 2026-12-13
"""

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS resting_open (
            order_id text PRIMARY KEY,
            symbol text NOT NULL,
            action text NOT NULL,
            price double precision NOT NULL,
            quantity double precision NOT NULL,
            placed_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS resting_open")
