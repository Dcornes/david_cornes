"""Whole games' order books, for backtesting (trading/book_history.py)

book_history: both platforms' books (best levels) on every change, for each game's winner markets,
soccer's markets, Bitcoin's 15-minute markets and whatever the auto trader trades, all the time the
server runs. book_history_markets: what each Kalshi ticker in it is (its symbol, group, kind, title,
start), to find a game's rows.

Revision ID: 0037
Revises: 0036
Created: 2026-12-13
"""

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS book_history (
            id bigserial PRIMARY KEY,
            kalshi_ticker text NOT NULL,
            at timestamptz NOT NULL,
            kalshi jsonb,
            polymarket jsonb
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS book_history_ticker_at ON book_history (kalshi_ticker, at)")
    op.execute("CREATE INDEX IF NOT EXISTS book_history_at ON book_history (at)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS book_history_markets (
            kalshi_ticker text PRIMARY KEY,
            symbol text NOT NULL,
            polymarket_market text,
            polymarket_is_yes boolean,
            market_group text,
            kind text,
            title text,
            start text,
            first_at timestamptz NOT NULL DEFAULT now(),
            last_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS book_history_markets")
    op.execute("DROP TABLE IF EXISTS book_history")
