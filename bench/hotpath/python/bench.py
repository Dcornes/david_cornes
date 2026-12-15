"""The hot-path benchmark in Python: the reference the other languages must match decision for decision.
The rules are in ../README.md ("The work"); keep every language's copy the same.

  python bench.py <pattern> [events]     pattern: plain | dod | pipeline-block | pipeline-spin | sharded
Prints one JSON line: language, pattern, events, decisions, checksum, ns/event, latency percentiles.
"""
import json
import queue
import struct
import sys
import threading
import time
from array import array
from collections import deque
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
LEVELS = 5
STRIDE = 4 * LEVELS * 2          # ints of book per event: K bids, K asks, P bids, P asks; (price, size) each
EDGE_MIN = 5                     # mils (0.5 cents) a contract, after Kalshi's fee
MAX_QTY = 5                      # contracts an order
POS_LIMIT = 20                   # contracts held either way, per market
COOLDOWN_US = 250_000            # no new order on a market within this long of its last
SHARDS = 4
PACE_PER_SECOND = 20_000         # the paced patterns' feed rate (about 20x tonight's busiest minute)


def fee_k(p: int) -> int:
    """Kalshi's taker fee a contract, in mils, rounded up: 0.07 x p x (1 - p)."""
    return (70 * p * (1000 - p) + 999_999) // 1_000_000


def load(limit: int | None):
    raw = (DATA / "events.bin").read_bytes()
    rec = struct.Struct("<qi" + "i" * STRIDE)
    n = len(raw) // rec.size if limit is None else min(limit, len(raw) // rec.size)
    ts = array("q")
    mk = array("i")
    book = array("i")
    for i in range(n):
        values = rec.unpack_from(raw, i * rec.size)
        ts.append(values[0])
        mk.append(values[1])
        book.extend(values[2:])
    markets = [line.split("\t") for line in (DATA / "markets.tsv").read_text(encoding="utf-8").splitlines()]
    tickers = [m[1] for m in markets]
    names = [m[2] for m in markets]
    return ts, mk, book, tickers, names


def fnv(bodies: list[bytes], decisions: list[tuple]) -> str:
    h = 0xcbf29ce484222325
    for body in bodies:
        for b in body:
            h = ((h ^ b) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    for d in decisions:
        for b in (",".join(map(str, d)) + ";").encode():
            h = ((h ^ b) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def walk(sell_px, sell_sz, buy_px, buy_sz, cap, kalshi_sells: bool):
    """Two books against each other, best levels first, while a contract's edge holds: the hundredths of a
    contract matched (up to cap) and the worst prices used, or (0, 0, 0)."""
    i = j = 0
    rem_s = sell_sz[0]
    rem_b = buy_sz[0]
    qty = 0
    worst_s = worst_b = 0
    while i < LEVELS and j < LEVELS and qty < cap:
        if rem_s <= 0 or rem_b <= 0:
            break
        s, b = sell_px[i], buy_px[j]
        edge = s - b - (fee_k(s) if kalshi_sells else fee_k(b))
        if edge < EDGE_MIN:
            break
        take = min(rem_s, rem_b, cap - qty)
        qty += take
        rem_s -= take
        rem_b -= take
        worst_s, worst_b = s, b
        if rem_s == 0:
            i += 1
            rem_s = sell_sz[i] if i < LEVELS else 0
        if rem_b == 0:
            j += 1
            rem_b = buy_sz[j] if j < LEVELS else 0
    return qty, worst_s, worst_b


# ---------------------------------------------------------------- plain: dicts, objects, json.dumps
class Plain:
    """Like the bot today: books as dicts of lists of (price, size) per market name, orders built with
    json.dumps from dicts."""

    def __init__(self, tickers, names):
        self.tickers, self.names = tickers, names
        self.books: dict[str, dict] = {}
        self.pos: dict[str, int] = {}
        self.last: dict[str, int] = {}
        self.orders = 0
        self.bodies: list[bytes] = []
        self.decisions: list[tuple] = []

    @staticmethod
    def event(ts, mk, book, i, tickers):
        """An event as the bot holds it: a dict of each platform's bids and asks as lists of (price, size)."""
        o = i * STRIDE
        def side(k):
            return [(book[k + 2 * x], book[k + 2 * x + 1]) for x in range(LEVELS) if book[k + 2 * x + 1] > 0]
        return (ts[i], tickers[mk[i]], {"kalshi": {"bids": side(o), "asks": side(o + 10)},
                                        "polymarket": {"bids": side(o + 20), "asks": side(o + 30)}})

    def on_event(self, seq, ts, ticker, books):
        self.books[ticker] = {platform: {"bids": list(b["bids"]), "asks": list(b["asks"])} for platform, b in books.items()}
        if ts - self.last.get(ticker, -10**18) < COOLDOWN_US:
            return
        k, p = self.books[ticker]["kalshi"], self.books[ticker]["polymarket"]
        pos = self.pos.get(ticker, 0)

        def cols(levels):
            px = [lv[0] for lv in levels] + [0] * (LEVELS - len(levels))
            sz = [lv[1] for lv in levels] + [0] * (LEVELS - len(levels))
            return px, sz
        kb, ka, pb, pa = cols(k["bids"]), cols(k["asks"]), cols(p["bids"]), cols(p["asks"])
        for direction in (1, 2):
            if direction == 1:  # sell on Kalshi at its bids, buy on Polymarket at its asks: long Polymarket
                cap = min(MAX_QTY, POS_LIMIT - pos) * 100
                qty, s, b = walk(*kb, *pa, cap, True) if cap > 0 else (0, 0, 0)
            else:               # buy on Kalshi at its asks, sell on Polymarket at its bids: short Polymarket
                cap = min(MAX_QTY, POS_LIMIT + pos) * 100
                qty, s, b = walk(*pb, *ka, cap, False) if cap > 0 else (0, 0, 0)
            n = qty // 100
            if n < 1:
                continue
            name = self._name(ticker)
            k_price, p_price = (s, b) if direction == 1 else (b, s)
            kalshi = {"ticker": ticker, "action": "sell" if direction == 1 else "buy", "side": "yes", "count": n,
                      "type": "limit", "yes_price_dollars": f"0.{k_price:03d}", "time_in_force": "immediate_or_cancel",
                      "client_order_id": f"b-{seq}-k"}
            poly = {"marketSlug": name, "intent": "BUY_LONG" if direction == 1 else "SELL_LONG",
                    "price": {"value": f"0.{p_price:03d}", "currency": "USD"}, "quantity": n, "tif": "IOC",
                    "clientOrderId": f"b-{seq}-p"}
            self.bodies.append(json.dumps(kalshi, separators=(",", ":")).encode())
            self.bodies.append(json.dumps(poly, separators=(",", ":")).encode())
            self.pos[ticker] = pos + (n if direction == 1 else -n)
            self.last[ticker] = ts
            self.orders += 2
            self.decisions.append((seq, ticker, direction, n, k_price, p_price))
            return

    def _name(self, ticker):
        if not hasattr(self, "_names"):
            self._names = dict(zip(self.tickers, self.names))
        return self._names[ticker]


# ---------------------------------------------------------------- dod: flat int arrays, pre-built orders
class Dod:
    """Data-oriented: markets by index, books in one flat int array, and each market's order bodies built
    once as byte pieces; an order only fills in its count, price and id."""

    def __init__(self, tickers, names):
        n = len(tickers)
        self.tickers = tickers
        self.state = array("i", [0]) * (n * STRIDE)
        self.pos = [0] * n
        self.last = [-10**18] * n
        self.orders = 0
        self.bodies: list[bytes] = []
        self.decisions: list[tuple] = []
        self.k_pre = [[f'{{"ticker":"{t}","action":"{a}","side":"yes","count":'.encode() for a in ("sell", "buy")] for t in tickers]
        self.p_pre = [[f'{{"marketSlug":"{nm}","intent":"{a}","price":{{"value":"0.'.encode() for a in ("BUY_LONG", "SELL_LONG")] for nm in names]
        self.fees = [fee_k(p) for p in range(1001)]

    def on_event(self, seq, ts, m, book, o):
        state = self.state
        base = m * STRIDE
        state[base:base + STRIDE] = book[o:o + STRIDE]
        if ts - self.last[m] < COOLDOWN_US:
            return
        pos = self.pos[m]
        fees = self.fees
        for direction in (1, 2):
            if direction == 1:
                cap = min(MAX_QTY, POS_LIMIT - pos) * 100
                so, bo, kalshi_sells = base, base + 30, True       # Kalshi bids against Polymarket asks
            else:
                cap = min(MAX_QTY, POS_LIMIT + pos) * 100
                so, bo, kalshi_sells = base + 20, base + 10, False  # Polymarket bids against Kalshi asks
            if cap <= 0:
                continue
            i = j = 0
            rem_s, rem_b = state[so + 1], state[bo + 1]
            qty = s = b = 0
            while i < LEVELS and j < LEVELS and qty < cap and rem_s > 0 and rem_b > 0:
                sp, bp = state[so + 2 * i], state[bo + 2 * j]
                if sp - bp - (fees[sp] if kalshi_sells else fees[bp]) < EDGE_MIN:
                    break
                take = min(rem_s, rem_b, cap - qty)
                qty += take
                rem_s -= take
                rem_b -= take
                s, b = sp, bp
                if rem_s == 0:
                    i += 1
                    rem_s = state[so + 2 * i + 1] if i < LEVELS else 0
                if rem_b == 0:
                    j += 1
                    rem_b = state[bo + 2 * j + 1] if j < LEVELS else 0
            n = qty // 100
            if n < 1:
                continue
            k_price, p_price = (s, b) if direction == 1 else (b, s)
            d = direction - 1
            seq_b = str(seq).encode()
            count = str(n).encode()
            self.bodies.append(b"".join((self.k_pre[m][d], count, b',"type":"limit","yes_price_dollars":"0.',
                                         b"%03d" % k_price, b'","time_in_force":"immediate_or_cancel","client_order_id":"b-',
                                         seq_b, b'-k"}')))
            self.bodies.append(b"".join((self.p_pre[m][d], b"%03d" % p_price, b'","currency":"USD"},"quantity":', count,
                                         b',"tif":"IOC","clientOrderId":"b-', seq_b, b'-p"}')))
            self.pos[m] = pos + (n if direction == 1 else -n)
            self.last[m] = ts
            self.orders += 2
            self.decisions.append((seq, self.tickers[m], direction, n, k_price, p_price))
            return


def percentiles(lat: list[int]) -> dict:
    lat.sort()
    def at(q):
        return lat[min(len(lat) - 1, int(q * len(lat)))] if lat else 0
    return {"p50_ns": at(0.5), "p99_ns": at(0.99), "p999_ns": at(0.999), "max_ns": lat[-1] if lat else 0}


def run_single(kind, ts, mk, book, tickers, names):
    n = len(ts)
    if kind == "plain":
        events = [Plain.event(ts, mk, book, i, tickers) for i in range(n)]
        def make():
            return Plain(tickers, names)
        def step(e, i):
            e.on_event(i, *events[i])
    else:
        def make():
            return Dod(tickers, names)
        def step(e, i):
            e.on_event(i, ts[i], mk[i], book, i * STRIDE)
    best = None
    for _ in range(3):  # throughput: the best of 3 runs
        engine = make()
        t0 = time.perf_counter_ns()
        for i in range(n):
            step(engine, i)
        elapsed = time.perf_counter_ns() - t0
        best = elapsed if best is None else min(best, elapsed)
    engine = make()  # latency: each event timed on its own
    lat = []
    clock = time.perf_counter_ns
    for i in range(n):
        t0 = clock()
        step(engine, i)
        lat.append(clock() - t0)
    return engine, best / n, percentiles(lat)


def run_pipeline(spin: bool, ts, mk, book, tickers, names):
    """A feed thread (standing in for the websocket reader) hands each event to the strategy thread, paced
    at PACE_PER_SECOND; latency is handing over to its decision done."""
    engine = Dod(tickers, names)
    n = len(ts)
    lat = [0] * n
    done = threading.Event()
    clock = time.perf_counter_ns
    if spin:
        ring: deque = deque()
        def consume():
            got = 0
            while got < n:
                if ring:
                    i, sent = ring.popleft()
                    engine.on_event(i, ts[i], mk[i], book, i * STRIDE)
                    lat[i] = clock() - sent
                    got += 1
            done.set()
        put = ring.append
    else:
        q: queue.SimpleQueue = queue.SimpleQueue()
        def consume():
            for _ in range(n):
                i, sent = q.get()
                engine.on_event(i, ts[i], mk[i], book, i * STRIDE)
                lat[i] = clock() - sent
            done.set()
        put = q.put
    worker = threading.Thread(target=consume, daemon=True)
    worker.start()
    gap = 1_000_000_000 // PACE_PER_SECOND
    start = clock()
    for i in range(n):
        due = start + i * gap
        while clock() < due:
            time.sleep(0)  # wait without holding the GIL, as a websocket read does
        put((i, clock()))
    done.wait()
    elapsed = clock() - start
    return engine, elapsed / n, percentiles(lat)


def run_sharded(ts, mk, book, tickers, names, paced: bool):
    """SHARDS strategy threads, each owning the markets m % SHARDS (its own books, positions and orders),
    fed by one thread; the order count is shared (under a lock, as an atomic would be)."""
    engines = [Dod(tickers, names) for _ in range(SHARDS)]
    lock = threading.Lock()
    queues = [queue.SimpleQueue() for _ in range(SHARDS)]
    n = len(ts)
    lat = [0] * n
    clock = time.perf_counter_ns
    shared = [0]

    def consume(k):
        e, q = engines[k], queues[k]
        while True:
            item = q.get()
            if item is None:
                return
            i, sent = item
            before = e.orders
            e.on_event(i, ts[i], mk[i], book, i * STRIDE)
            if e.orders != before:
                with lock:
                    shared[0] += e.orders - before
            lat[i] = clock() - sent
    workers = [threading.Thread(target=consume, args=(k,), daemon=True) for k in range(SHARDS)]
    for w in workers:
        w.start()
    gap = 1_000_000_000 // PACE_PER_SECOND
    start = clock()
    for i in range(n):
        if paced:
            due = start + i * gap
            while clock() < due:
                time.sleep(0)
        queues[mk[i] % SHARDS].put((i, clock()))
    for q in queues:
        q.put(None)
    for w in workers:
        w.join()
    elapsed = clock() - start
    merged = Dod.__new__(Dod)
    merged.bodies, merged.decisions = [], []
    pairs = sorted(((d, engines[k].bodies[2 * x], engines[k].bodies[2 * x + 1])
                    for k in range(SHARDS) for x, d in enumerate(engines[k].decisions)), key=lambda t: t[0][0])
    for d, kb, pb in pairs:
        merged.decisions.append(d)
        merged.bodies += [kb, pb]
    return merged, elapsed / n, percentiles(lat)


def main() -> None:
    pattern = sys.argv[1] if len(sys.argv) > 1 else "dod"
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 200_000
    ts, mk, book, tickers, names = load(limit)
    if pattern in ("plain", "dod"):
        engine, ns, lat = run_single(pattern, ts, mk, book, tickers, names)
    elif pattern in ("pipeline-block", "pipeline-spin"):
        engine, ns, lat = run_pipeline(pattern.endswith("spin"), ts, mk, book, tickers, names)
    elif pattern == "sharded":
        _, ns, _ = run_sharded(ts, mk, book, tickers, names, paced=False)  # throughput, as fast as it can
        engine, _, lat = run_sharded(ts, mk, book, tickers, names, paced=True)
    else:
        raise SystemExit(f"unknown pattern {pattern}")
    print(json.dumps({"language": "Python 3.12", "pattern": pattern, "events": len(ts), "decisions": len(engine.decisions),
                      "checksum": fnv(engine.bodies, engine.decisions), "ns_per_event": round(ns, 1), **lat}))


if __name__ == "__main__":
    main()
