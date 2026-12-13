"""The database tables, as SQLAlchemy models. Changes to them go through a migration
(backend/migrations/versions); see backend/migrations/README.md."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    REAL, BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, LargeBinary, Numeric, SmallInteger, Text, false, func, text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class GpxDay(Base):
    """A ski day analysed from a GPX file recorded with Slopes (lifts/lift_vertical/gpx_days.py):
    rides, laps, runs skied and heat, keyed by the file's SHA-256. No GPS points. The heat grid is
    packed (lift_vertical.gpx_days.pack_heat; migration 0006)."""

    __tablename__ = "gpx_days"

    file_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    file_name: Mapped[str] = mapped_column(Text)
    resort: Mapped[str | None] = mapped_column(Text)
    start_date: Mapped[date | None] = mapped_column(Date)
    rides: Mapped[list] = mapped_column(JSONB)
    laps: Mapped[list] = mapped_column(JSONB)
    runs: Mapped[dict | None] = mapped_column(JSONB)
    heat: Mapped[bytes | None] = mapped_column(LargeBinary)
    points: Mapped[int] = mapped_column(Integer)
    analysed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SnowDay(Base):
    """New snow at a resort on a day, measured over a window of hours."""

    __tablename__ = "snow_days"

    resort: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    window_hours: Mapped[int] = mapped_column(Integer, primary_key=True)
    new_snow_in: Mapped[float | None] = mapped_column(REAL)
    station: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SnowDepth(Base):
    """A snow station's daily snow depth (SNOTEL's daily reading), for the ski page's season chart
    (app/snow_seasons.py). Past days don't change, so only new days are fetched."""

    __tablename__ = "snow_depths"

    station: Mapped[str] = mapped_column(Text, primary_key=True)  # SNOTEL triplet, e.g. '590:MT:SNTL'
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    depth_in: Mapped[float] = mapped_column(REAL)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CacheEntry(Base):
    """A cached response from another site (snow report, Lift Blog data), refreshed when stale."""

    __tablename__ = "cache_entries"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    data: Mapped[dict] = mapped_column(JSONB)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PriceSample(Base):
    """A markets page's chart history: a symbol's best bid and ask on one exchange (or platform),
    sampled every 10 seconds. Only the past hour is kept."""

    __tablename__ = "price_samples"
    __table_args__ = (Index("price_samples_sampled_at", "sampled_at"),)  # for deleting old rows

    page: Mapped[str] = mapped_column(Text, primary_key=True)  # 'markets' or 'predictions'
    symbol: Mapped[str] = mapped_column(Text, primary_key=True)  # e.g. 'BTC-USDT', 'Raiders win'
    venue: Mapped[str] = mapped_column(Text, primary_key=True)  # e.g. 'Kraken', 'Kalshi'
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    bid: Mapped[Decimal | None] = mapped_column(Numeric)  # null when there was none at the time
    ask: Mapped[Decimal | None] = mapped_column(Numeric)


class Exchange(Base):
    """A crypto exchange the live markets page can stream from. Set active to turn it on or off;
    the server picks the change up within 15 seconds while the page is being watched."""

    __tablename__ = "exchanges"

    key: Mapped[str] = mapped_column(Text, primary_key=True)  # the collector's stream name, e.g. 'binance'
    name: Mapped[str] = mapped_column(Text)  # shown on the page, e.g. 'Binance.US'
    active: Mapped[bool] = mapped_column(Boolean, server_default=false())
    note: Mapped[str | None] = mapped_column(Text)  # e.g. 'KRW prices converted to USDT'
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Order(Base):
    """An order on the trading screen's spread books (migration 0011). `live`: a real order, not paper."""

    __tablename__ = "orders"

    client_order_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)  # client_order_ids
    live: Mapped[bool] = mapped_column(Boolean, server_default=false())
    symbol: Mapped[str] = mapped_column(Text)
    book: Mapped[str] = mapped_column(Text)
    side: Mapped[str] = mapped_column(Text)
    limit_price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    quantity: Mapped[Decimal] = mapped_column(Numeric(16, 2))
    filled: Mapped[Decimal] = mapped_column(Numeric(16, 2))
    status: Mapped[str] = mapped_column(Text)  # open, filled or cancelled
    reason: Mapped[str | None] = mapped_column(Text)  # why it was cancelled: "user" or "game over"
    ticker: Mapped[str | None] = mapped_column(Text)  # the game's Kalshi market
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # its book's best price to trade against when placed (migration 0014): what slippage is measured from
    arrival_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    # a reload order's clip (migration 0016): this many work at a time; null: all of it at once
    clip_quantity: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    auto: Mapped[bool] = mapped_column(Boolean, server_default=false())  # placed by the auto trader (migration 0018)
    # a paper order held back this long before it reached the paper book, simulating latency (migration 0020)
    delay_ms: Mapped[int | None] = mapped_column(Integer)
    # the settings it was placed under (migration 0029, trading_strategies); null: from before
    strategy_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("trading_strategies.id"), index=True)
    # its market's instrument group (migration 0030, auto_trader.INSTRUMENT_GROUPS); null: not known
    instrument_group: Mapped[str | None] = mapped_column(Text, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TradingStrategy(Base):
    """A set of the auto trader tab's settings and the settings tab's, as saved (migration 0029):
    each order links to the one it was placed under (orders.strategy_id)."""

    __tablename__ = "trading_strategies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    settings: Mapped[dict] = mapped_column(JSONB)  # the auto trader tab's (auto_trader.Settings)
    options: Mapped[dict] = mapped_column(JSONB)  # the settings tab's (auto_trader.Options)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Trade(Base):
    """A fill of an order (joined on client_order_id); its legs are in kalshi_trades and polymarket_trades."""

    __tablename__ = "trades"

    trade_id: Mapped[str] = mapped_column(Text, primary_key=True)
    client_order_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("orders.client_order_id"), index=True)
    live: Mapped[bool] = mapped_column(Boolean, server_default=false())
    symbol: Mapped[str] = mapped_column(Text)
    book: Mapped[str] = mapped_column(Text)
    side: Mapped[str] = mapped_column(Text)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    quantity: Mapped[Decimal] = mapped_column(Numeric(16, 2))
    fees: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    fees_known: Mapped[bool] = mapped_column(Boolean)
    gross_pnl: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    net_pnl: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    traded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class KalshiTrade(Base):
    """A trade's Kalshi leg."""

    __tablename__ = "kalshi_trades"

    trade_id: Mapped[str] = mapped_column(Text, ForeignKey("trades.trade_id"), primary_key=True)
    client_order_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("orders.client_order_id"), index=True)
    live: Mapped[bool] = mapped_column(Boolean, server_default=false())
    ticker: Mapped[str | None] = mapped_column(Text)
    exchange_order_id: Mapped[str | None] = mapped_column(Text, index=True)  # Kalshi's order_id
    exchange_trade_ids: Mapped[list[str] | None] = mapped_column(ARRAY(Text))  # its fill (trade) ids
    status: Mapped[str] = mapped_column(Text, server_default="paper")  # paper, or a live leg's outcome
    message: Mapped[str | None] = mapped_column(Text)  # the platform's error, or why it wasn't sent
    action: Mapped[str] = mapped_column(Text)
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))  # a live leg's limit
    price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    quantity: Mapped[Decimal] = mapped_column(Numeric(16, 2))
    best_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))  # best ask (buy) or bid (sell) as it filled
    best_quantity: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    position: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))  # in the market, after the leg
    fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    latency_ms: Mapped[int | None] = mapped_column(Integer)  # a live leg: fill seen to the platform's answer (0015)
    # a market hedge sent for this leg (0025, live_orders.hedge_at_market): what was sent, filled and at what price
    market_hedge: Mapped[dict | None] = mapped_column(JSONB)
    traded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PolymarketTrade(Base):
    """A trade's Polymarket leg."""

    __tablename__ = "polymarket_trades"

    trade_id: Mapped[str] = mapped_column(Text, ForeignKey("trades.trade_id"), primary_key=True)
    client_order_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("orders.client_order_id"), index=True)
    live: Mapped[bool] = mapped_column(Boolean, server_default=false())
    token_id: Mapped[str | None] = mapped_column(Text)
    exchange_order_id: Mapped[str | None] = mapped_column(Text, index=True)  # Polymarket's order id
    exchange_trade_ids: Mapped[list[str] | None] = mapped_column(ARRAY(Text))  # its fill (trade) ids
    status: Mapped[str] = mapped_column(Text, server_default="paper")  # paper, or a live leg's outcome
    message: Mapped[str | None] = mapped_column(Text)  # the platform's error, or why it wasn't sent
    action: Mapped[str] = mapped_column(Text)
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))  # a live leg's limit
    price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    quantity: Mapped[Decimal] = mapped_column(Numeric(16, 2))
    best_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))  # best ask (buy) or bid (sell) as it filled
    best_quantity: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    position: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))  # in the market, after the leg
    fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    latency_ms: Mapped[int | None] = mapped_column(Integer)  # a live leg: fill seen to the platform's answer (0015)
    # a market hedge sent for this leg (0025, live_orders.hedge_at_market): what was sent, filled and at what price
    market_hedge: Mapped[dict | None] = mapped_column(JSONB)
    traded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TradingReset(Base):
    """When the trading screen's paper accounts were reset (migration 0012)."""

    __tablename__ = "trading_resets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reset_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TradingAdjustment(Base):
    """Money added to or taken from a paper account on the trading screen (migration 0013)."""

    __tablename__ = "trading_adjustments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    adjusted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AutoTradingSettings(Base):
    """The trading screen's auto trader: its one row of settings (migration 0018, trading/auto_trader.py)."""

    __tablename__ = "auto_trading_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)  # always 1
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")  # contracts a trade
    edge: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False, server_default="0.01")  # dollars beyond breakeven
    min_volume: Mapped[float] = mapped_column(Numeric(16, 2), nullable=False, server_default="0")  # Kalshi contracts traded
    top: Mapped[int] = mapped_column(Integer, nullable=False, server_default="25")  # the most traded markets, at most
    # "total": most traded by Kalshi's total volume; "5m": by both platforms' last 5 minutes (migration 0027)
    rank_by: Mapped[str] = mapped_column(Text, nullable=False, server_default="total")
    # the trading screen's settings tab (migration 0020): paper latency (new paper orders, the page's and the auto
    # trader's, held back this long)
    paper_delay_on: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    paper_delay_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="250")
    # the live cushion (migration 0020): cents worse than the price seen a live leg may fill; null: LIVE_CUSHION_CENTS, or 2
    live_cushion_cents: Mapped[Decimal | None] = mapped_column(Numeric(4, 2))
    # skip risky prices (migration 0021, auto_trader.too_risky): null leaves that check off
    fast_move_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    fast_seconds: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, server_default="2")
    max_past_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    order_type: Mapped[str] = mapped_column(Text, nullable=False, server_default="ioc")
    rest_edge_cents: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, server_default="3")
    worst_hedge_cents: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, server_default="2")
    unhedged_cap: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    rest_markets: Mapped[int] = mapped_column(Integer, nullable=False, server_default="3")
    min_rest_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="2000")
    settle_stop_seconds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="60")
    # the market hedge (migration 0023, live_orders.hedge_at_market)
    market_hedge: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # its worst price, cents past the price seen (migration 0024); null: no cap
    market_hedge_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    # the instrument groups the auto trader is active in (0026, auto_trader.INSTRUMENT_GROUPS); NULL: all
    instrument_groups: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    # resting: an order stays put until Kalshi moves more than this many cents (0026); null: off
    rest_hold_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    # resting: each hedge try after the first, this many cents worse (0028, live_orders.hedge_kalshi)
    hedge_step_cents: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, server_default="2")
    # each instrument group's own values for some of these (0030, auto_trader.GROUP_KEYS and for_group)
    group_options: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # only markets with every platform's best bid at least / ask at most this, cents (0031, auto_trader.outside_range); null: no bound
    min_bid_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    max_ask_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    # skip markets whose mid is in this middle band, cents (0031); null: off
    skip_mid_from_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    skip_mid_to_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    # a second band of mids to skip, cents (0032); null: off
    skip_mid2_from_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    skip_mid2_to_cents: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TradingSettlement(Base):
    """A finished market's paper positions closed at its result (migration 0019, trading/paper_trading.py)."""

    __tablename__ = "trading_settlements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(Text, nullable=False)
    ticker: Mapped[str] = mapped_column(Text, nullable=False)  # the Kalshi market whose result it was
    value: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False)  # what a YES paid: 1 or 0
    settled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
