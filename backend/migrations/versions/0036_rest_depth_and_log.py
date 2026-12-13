"""Resting orders: the least Kalshi depth to rest on, and a row per resting order once it's done

auto_trading_settings.rest_min_depth: a resting order needs at least this many times its quantity
on Kalshi between the best price and its hedge's worst price (trading/resting.py), or it's pulled.
None: off. A group may have its own (group_options).

resting_order_log: each resting order (paper or live) once done, with how it ended and why it was
cancelled (trading/rest_log.py).

Revision ID: 0036
Revises: 0035
Created: 2026-12-13
"""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE auto_trading_settings ADD COLUMN IF NOT EXISTS rest_min_depth numeric(6, 2)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS resting_order_log (
            id bigserial PRIMARY KEY,
            live boolean NOT NULL,
            symbol text NOT NULL,
            action text NOT NULL,
            price numeric(6, 4) NOT NULL,
            quantity numeric(12, 4) NOT NULL,
            filled numeric(12, 4) NOT NULL,
            kalshi_price numeric(6, 4) NOT NULL,
            order_id text,
            placed_at timestamptz NOT NULL,
            ended_at timestamptz NOT NULL,
            rested_ms integer NOT NULL,
            outcome text NOT NULL,
            reason_kind text,
            reason text
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS resting_order_log_placed_at ON resting_order_log (placed_at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS resting_order_log")
    op.execute("ALTER TABLE auto_trading_settings DROP COLUMN IF EXISTS rest_min_depth")
