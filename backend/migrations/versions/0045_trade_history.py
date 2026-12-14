"""Trade prints of the recorder tab's markets (trading/book_history.py), for backtests' fills

trade_history: each trade on Kalshi or Polymarket US in a market being recorded, as it arrived: its
price and taker's side in the recorded market's terms (Kalshi's YES; Polymarket's as the symbol's
side, like book_history), keyed by the market's Kalshi ticker and the recording's id.

Revision ID: 0045
Revises: 0044
Created: 2026-12-14
"""

from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS trade_history (
            kalshi_ticker text NOT NULL,
            platform text NOT NULL,
            at timestamptz NOT NULL,
            price numeric(6,4) NOT NULL,
            quantity numeric(14,2) NOT NULL,
            taker text,
            recording_id integer
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS trade_history_recording ON trade_history (recording_id, at)")
    op.execute("CREATE INDEX IF NOT EXISTS trade_history_at ON trade_history (at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS trade_history")
