"""Export one stretch of the recorder's books (book_history, the dev database) into data/events.bin and
data/markets.tsv: the input every benchmark replays. Kalshi's data stays on this PC (data/ is Git-ignored).

events.bin, little-endian, one fixed 172-byte record per book update, in time order:
  int64 ts_us, int32 market index, then Kalshi bids, Kalshi asks, Polymarket bids, Polymarket asks:
  5 levels each of (int32 price in mils, i.e. thousandths of a dollar; int32 size in hundredths of a
  contract), best first; a missing level is (0, 0).
markets.tsv: index, Kalshi ticker, Polymarket name (the recorder's symbol, without tabs).

Usage: python export_events.py "2026-12-14 20:00-06" "2026-12-14 21:00-06"
"""
import json
import os
import re
import struct
import sys
from pathlib import Path

import psycopg

HERE = Path(__file__).parent
LEVELS = 5
RECORD = struct.Struct("<qi" + "i" * (4 * LEVELS * 2))


def database_url() -> str:
    env = Path(__file__).resolve().parents[2] / "backend" / ".env"
    for line in env.read_text(encoding="utf-8").splitlines():
        if line.startswith("DATABASE_URL_DEV="):
            return re.sub(r"^postgresql\+\w+://", "postgresql://", line.split("=", 1)[1].strip().strip("'\""))
    raise SystemExit("DATABASE_URL_DEV isn't in backend/.env")


def ascii_name(name: str) -> str:
    """Plain ASCII without quotes or backslashes, so every language writes the same order bytes."""
    name = name.replace("\u2265", ">=").replace("\u2264", "<=").replace("\t", " ").replace('"', "'").replace("\\", "/")
    return "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in name)


def side(levels) -> list[int]:
    out = []
    for price, size in (levels or [])[:LEVELS]:
        out += [round(float(price) * 1000), round(float(size) * 100)]
    return out + [0, 0] * (LEVELS - len(out) // 2)


def main(start: str, end: str) -> None:
    (HERE / "data").mkdir(exist_ok=True)
    markets: dict[str, int] = {}
    names: dict[str, str] = {}
    count = 0
    with psycopg.connect(database_url()) as c, open(HERE / "data" / "events.bin", "wb") as out:
        for ticker, symbol in c.execute(
                "SELECT DISTINCT b.kalshi_ticker, m.symbol FROM book_history b JOIN book_history_markets m "
                "ON m.kalshi_ticker = b.kalshi_ticker WHERE b.at >= %s AND b.at < %s", (start, end)):
            names.setdefault(ticker, ascii_name(symbol or ticker))
        cursor = c.cursor(name="events")
        cursor.itersize = 20000
        cursor.execute("SELECT kalshi_ticker, (extract(epoch from at) * 1000000)::bigint, kalshi::text, polymarket::text "
                       "FROM book_history WHERE at >= %s AND at < %s ORDER BY at, id", (start, end))
        for ticker, ts, kalshi, poly in cursor:
            index = markets.setdefault(ticker, len(markets))
            k = json.loads(kalshi) if kalshi else {}
            p = json.loads(poly) if poly else {}
            out.write(RECORD.pack(ts, index, *side(k.get("bids")), *side(k.get("asks")),
                                  *side(p.get("bids")), *side(p.get("asks"))))
            count += 1
    with open(HERE / "data" / "markets.tsv", "w", encoding="utf-8", newline="\n") as f:
        for ticker, index in markets.items():
            f.write(f"{index}\t{ticker}\t{names.get(ticker, ticker)}\n")
    print(f"{count} events, {len(markets)} markets, {os.path.getsize(HERE / 'data' / 'events.bin') / 1e6:.0f} MB")


if __name__ == "__main__":
    main(*(sys.argv[1:3] if len(sys.argv) > 2 else ("2026-12-14 20:00-06", "2026-12-14 21:00-06")))
