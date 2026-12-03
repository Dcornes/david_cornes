"""The database tables, as SQLAlchemy models. Changes to them go through a migration
(backend/migrations/versions); see backend/migrations/README.md."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import REAL, BigInteger, Boolean, Date, DateTime, Index, Integer, LargeBinary, Numeric, Text, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class SkiDay(Base):
    """An analysed Strava ski day: rides and laps, and the runs skied and heat (lifts/lift_vertical)."""

    __tablename__ = "ski_days"

    activity_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    resort: Mapped[str | None] = mapped_column(Text)
    rides: Mapped[list] = mapped_column(JSONB)
    laps: Mapped[list] = mapped_column(JSONB)
    analysed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    start_date: Mapped[date | None] = mapped_column(Date)
    runs: Mapped[dict | None] = mapped_column(JSONB)
    heat: Mapped[list | None] = mapped_column(JSONB)


class GpxDay(Base):
    """A ski day analysed from a GPX file recorded with Slopes (lifts/lift_vertical/gpx_days.py):
    the same results as a SkiDay, keyed by the file's SHA-256. No GPS points. The heat grid is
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
