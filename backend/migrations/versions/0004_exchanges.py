"""exchanges: the crypto exchanges the live markets page can stream from, each switchable on or off

The server reads the active ones every 15 seconds while the page is being watched, so turning one
on or off takes effect while it runs, e.g.:
    UPDATE exchanges SET active = true, updated_at = now() WHERE key = 'okx';

Revision ID: 0004
Revises: 0003
Created: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# Every exchange with a client in collector/market_data (ALL_STREAMS), with its display name and a
# note when its prices are converted to USDT. The three that ran before are active.
EXCHANGES = [
    ("okx", "OKX", False, None),
    ("kraken", "Kraken", True, None),
    ("binance", "Binance.US", True, None),
    ("cryptocom", "Crypto.com", True, None),
    ("bitstamp", "Bitstamp", False, None),
    ("coinbase", "Coinbase", False, None),
    ("gemini", "Gemini", False, None),
    ("bitfinex", "Bitfinex", False, None),
    ("bitkub", "Bitkub", False, "THB prices converted to USDT"),
    ("upbit", "Upbit", False, "KRW prices converted to USDT"),
    ("bithumb", "Bithumb", False, "KRW prices converted to USDT"),
    ("kucoin", "KuCoin", False, None),
    ("gate", "Gate", False, None),
    ("mexc", "MEXC", False, None),
    ("korbit", "Korbit", False, "KRW prices converted to USDT"),
    ("coinone", "Coinone", False, "KRW prices converted to USDT"),
    ("valr", "VALR", False, "ZAR prices converted to USDT"),
    ("btcmarkets", "BTC Markets", False, "AUD prices converted to USDT"),
    ("indodax", "Indodax", False, "IDR prices converted to USDT (polled)"),
]


def upgrade() -> None:
    table = op.create_table(
        "exchanges",
        sa.Column("key", sa.Text(), primary_key=True),  # the collector's stream name, e.g. 'binance'
        sa.Column("name", sa.Text(), nullable=False),  # shown on the page, e.g. 'Binance.US'
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.bulk_insert(table, [{"key": k, "name": n, "active": a, "note": note} for k, n, a, note in EXCHANGES])


def downgrade() -> None:
    op.drop_table("exchanges")
