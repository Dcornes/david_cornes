"""The Python bot's own decide() (trading/auto_trader.py) over a recorded stretch, printed like
tools/replay_decide.cpp: seq side limit past available (ten-thousandths of a dollar, hundredths of a
contract). Usage: python decide_reference.py <events.bin> <edge, ten-thousandths> <kalshi rate> <polymarket rate> [events]"""
import struct
import sys
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(repo / "trading"), str(repo / "backend"), str(repo / "prediction_markets")]
from trading import auto_trader  # noqa: E402

LEVELS = 5
REC = struct.Struct("<qi" + "i" * 40)


def main() -> None:
    path, edge, k_rate, p_rate = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
    limit = int(sys.argv[5]) if len(sys.argv) > 5 else None
    settings = auto_trader.Settings(quantity=1, edge=edge / 10_000, min_volume=0.0, top=10)
    raw = Path(path).read_bytes()
    count = len(raw) // REC.size if limit is None else min(limit, len(raw) // REC.size)
    out, decisions = [], 0
    for seq in range(count):
        v = REC.unpack_from(raw, seq * REC.size)[2:]
        side = [[(v[s * 10 + 2 * x] / 1000, v[s * 10 + 2 * x + 1] / 100) for x in range(LEVELS) if v[s * 10 + 2 * x + 1] > 0] for s in range(4)]
        depth = {"Kalshi": {"bids": side[0], "asks": side[1]}, "Polymarket": {"bids": side[2], "asks": side[3]}}
        snapshot = {"exchanges": [
            {"exchange": name, "bid": d["bids"][0][0] if d["bids"] else None, "bid_quantity": d["bids"][0][1] if d["bids"] else None,
             "ask": d["asks"][0][0] if d["asks"] else None, "ask_quantity": d["asks"][0][1] if d["asks"] else None}
            for name, d in depth.items()]}
        details: dict = {}
        decision = auto_trader.decide(settings, snapshot, depth, {"Kalshi": k_rate, "Polymarket": p_rate}, details)
        if decision:
            side_name, price = decision
            out.append(f"{seq} {side_name} {round(price * 10_000)} {round(details['past'] * 10_000)} {round(details['available'] * 100)}")
            decisions += 1
    sys.stdout.write("\n".join(out) + ("\n" if out else ""))
    print(f"{count} events, {decisions} decisions", file=sys.stderr)


if __name__ == "__main__":
    main()
