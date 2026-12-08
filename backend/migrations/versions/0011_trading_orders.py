"""orders, trades, kalshi_trades, polymarket_trades: the spread trading screen's orders and fills

Each order placed on a spread book is a row in orders, keyed by its client_order_id: the next
number from the client_order_ids sequence, which carries on where it left off when the server
restarts (the platforms' order APIs take a client order id too). Each fill is a row in trades,
which joins to its order on client_order_id; its two legs are a row each in kalshi_trades and
polymarket_trades, which join to the trade on trade_id (and to the order on client_order_id), with
the platform's own order id and trade (fill) id from its replies (empty for paper trades, which
send nothing). `live` says whether it was a real order or trade (true: its fills send orders to
the platforms, see app/live_orders.py) or paper trading (false). Each order keeps its game's Kalshi
market (so an order restored after a restart can't fill on another game with the same team) and,
once cancelled, why. Each leg row keeps what happened to it: "paper", or for a live leg the order
sent (limit price) and the platform's answer (status, message, its fill ids), the platform's best
price on that side as it filled, and the position in the market after it. Written only by a
local server (app/order_store.py), which also reads them back when it starts.

Revision ID: 0011
Revises: 0010
Created: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

PRICE = sa.Numeric(10, 4)  # dollars; a spread can be below zero
QUANTITY = sa.Numeric(16, 2)  # contracts
MONEY = sa.Numeric(14, 6)  # fees and P/L, in dollars


def upgrade() -> None:
    op.execute("CREATE SEQUENCE client_order_ids")
    op.create_table(
        "orders",
        sa.Column("client_order_id", sa.BigInteger(), primary_key=True),
        sa.Column("live", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("symbol", sa.Text(), nullable=False),  # e.g. "Cowboys win"
        sa.Column("book", sa.Text(), nullable=False),  # "Kalshi-Polymarket" or "Polymarket-Kalshi"
        sa.Column("side", sa.Text(), nullable=False),  # buy or sell
        sa.Column("limit_price", PRICE, nullable=False),
        sa.Column("quantity", QUANTITY, nullable=False),
        sa.Column("filled", QUANTITY, nullable=False),
        sa.Column("status", sa.Text(), nullable=False),  # open, filled or cancelled
        sa.Column("reason", sa.Text(), nullable=True),  # why it was cancelled: "user" or "game over"
        sa.Column("ticker", sa.Text(), nullable=True),  # the game's Kalshi market for the symbol
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "trades",
        sa.Column("trade_id", sa.Text(), primary_key=True),
        sa.Column("client_order_id", sa.BigInteger(), sa.ForeignKey("orders.client_order_id"), nullable=False, index=True),
        sa.Column("live", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("book", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("price", PRICE, nullable=False),  # the spread it filled at
        sa.Column("quantity", QUANTITY, nullable=False),
        sa.Column("fees", MONEY, nullable=False),
        sa.Column("fees_known", sa.Boolean(), nullable=False),
        sa.Column("gross_pnl", MONEY, nullable=False),
        sa.Column("net_pnl", MONEY, nullable=False),
        sa.Column("traded_at", sa.DateTime(timezone=True), nullable=False),
    )
    for table, instrument in (("kalshi_trades", "ticker"), ("polymarket_trades", "token_id")):
        op.create_table(
            table,
            sa.Column("trade_id", sa.Text(), sa.ForeignKey("trades.trade_id"), primary_key=True),
            sa.Column("client_order_id", sa.BigInteger(), sa.ForeignKey("orders.client_order_id"), nullable=False, index=True),
            sa.Column("live", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column(instrument, sa.Text(), nullable=True),  # the platform's market (null if it wasn't known)
            sa.Column("exchange_order_id", sa.Text(), nullable=True, index=True),  # the platform's order id
            # its trade (fill) ids: one order can fill against several
            sa.Column("exchange_trade_ids", sa.ARRAY(sa.Text()), nullable=True),
            # paper, or a live leg's outcome: sending, filled, partial, unfilled, not_sent or failed
            sa.Column("status", sa.Text(), nullable=False, server_default="paper"),
            sa.Column("message", sa.Text(), nullable=True),  # the platform's error, or why it wasn't sent
            sa.Column("action", sa.Text(), nullable=False),  # buy or sell (YES)
            sa.Column("limit_price", PRICE, nullable=True),  # a live leg's limit (the fill price and the cushion)
            sa.Column("price", PRICE, nullable=False),  # the fill's price (a live leg: its average fill price)
            sa.Column("quantity", QUANTITY, nullable=False),  # contracts (a live leg: how many filled)
            # the platform's best price on the side the leg traded against as it filled (best ask
            # for a buy, best bid for a sell), and the contracts there
            sa.Column("best_price", PRICE, nullable=True),
            sa.Column("best_quantity", QUANTITY, nullable=True),
            # the position in the market after the leg (YES above zero, NO below): the paper account's,
            # or for a live leg the platform's own (null if it couldn't be had)
            sa.Column("position", QUANTITY, nullable=True),
            sa.Column("fee", MONEY, nullable=True),  # null if the platform's fee rate wasn't known
            sa.Column("traded_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("polymarket_trades")
    op.drop_table("kalshi_trades")
    op.drop_table("trades")
    op.drop_table("orders")
    op.execute("DROP SEQUENCE client_order_ids")
