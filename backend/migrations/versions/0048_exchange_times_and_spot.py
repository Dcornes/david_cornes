"""The exchanges' own times on recorded books, and Bitcoin's spot price beside them (trading/spot_history.py)

book_history.kalshi_at / polymarket_at: the time each platform put on its book's last change (Kalshi's
ts_ms, Polymarket's transactTime), beside `at`, this computer's time when it arrived: how far behind
each feed runs. spot_history: Bitcoin's price on an exchange (Coinbase's public ticker) while Bitcoin
markets are recorded, for a backtest to see the moves its markets follow.

Revision ID: 0048
Revises: 0047
Created: 2026-12-14
"""

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # nullable, no default: only the table's description changes, not its rows (instant, even when large)
    op.execute("ALTER TABLE book_history ADD COLUMN IF NOT EXISTS kalshi_at timestamptz")
    op.execute("ALTER TABLE book_history ADD COLUMN IF NOT EXISTS polymarket_at timestamptz")
    op.execute("""
        CREATE TABLE IF NOT EXISTS spot_history (
            id bigserial PRIMARY KEY,
            source text NOT NULL,
            symbol text NOT NULL,
            at timestamptz NOT NULL,
            exchange_at timestamptz,
            price numeric NOT NULL,
            bid numeric,
            ask numeric
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS spot_history_symbol_at ON spot_history (symbol, at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS spot_history")
    op.execute("ALTER TABLE book_history DROP COLUMN IF EXISTS polymarket_at")
    op.execute("ALTER TABLE book_history DROP COLUMN IF EXISTS kalshi_at")
