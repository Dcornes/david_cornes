"""The order books around each trade (trading/book_tape.py): a capture per trade (from a second before
it until its Kalshi hedge was answered), and its books on every change meanwhile

Revision ID: 0034
Revises: 0033
Created: 2026-12-13
"""

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS book_captures (
            trade_id text PRIMARY KEY,
            symbol text NOT NULL,
            live boolean NOT NULL,
            started_at timestamptz NOT NULL,
            ended_at timestamptz,
            note text
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS book_captures_started_at ON book_captures (started_at)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS book_snapshots (
            id bigserial PRIMARY KEY,
            trade_id text NOT NULL,
            at timestamptz NOT NULL,
            kalshi jsonb,
            polymarket jsonb
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS book_snapshots_trade_at ON book_snapshots (trade_id, at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS book_snapshots")
    op.execute("DROP TABLE IF EXISTS book_captures")
