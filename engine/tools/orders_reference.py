"""Check the engine's order bodies (tools/order_bodies) against the Python bot's own send_kalshi and
send_polymarket on random orders. The Python side runs against an in-memory fake exchange
(httpx.MockTransport): nothing goes over the network, and the keys are RFC 8032's published test key.
Usage: python orders_reference.py [cases]"""
import asyncio
import base64
import json
import random
import subprocess
import sys
from pathlib import Path

import httpx

repo = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(repo / "trading"), str(repo / "backend"), str(repo / "prediction_markets")]
from app import rate_limits  # noqa: E402
from prediction_markets.kalshi_ws import KalshiKey  # noqa: E402
from prediction_markets.polymarket_us import PolymarketUSKey  # noqa: E402
from trading import live_orders  # noqa: E402

SEED = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
KALSHI_KEY = KalshiKey("test", base64.b64encode(bytes.fromhex("302e020100300506032b657004220420") + SEED).decode())
PM_KEY = PolymarketUSKey("test", base64.b64encode(SEED + bytes(32)).decode())


async def no_wait(*_args, **_kwargs) -> None:
    return None


def cases(count: int) -> list[tuple]:
    rng = random.Random(7)
    out = []
    for i in range(count):
        action = rng.choice(["buy", "sell"])
        price = rng.choice([rng.randint(1, 99) * 100, rng.randint(50, 9950), rng.randint(1, 99) * 100 + 50])
        quantity = rng.choice([rng.randint(1, 60) * 100, rng.randint(1, 6000)])
        cushion = rng.choice([0, 100, 200, 50, rng.randint(0, 600)])
        if i % 2:
            out.append(("kalshi", f"KXTEST-26DEC14-T{i}", f"coid-{i}", action, price, quantity, cushion,
                        rng.choice(["immediate_or_cancel", "good_till_canceled"])))
        else:
            out.append(("polymarket", f"test-market-{i}", rng.randint(0, 1), action, price, quantity, cushion))
    return out


async def python_bodies(all_cases: list[tuple]) -> list[tuple[int, dict]]:
    captured: list[dict] = []

    def exchange(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            captured.append(json.loads(request.content))
            if "kalshi" in request.url.host:
                return httpx.Response(200, json={"order_id": "o", "fill_count": "0"})
            return httpx.Response(200, json={"id": "o", "executions": []})
        return httpx.Response(200, json={})

    for bucket in (rate_limits.KALSHI_WRITE, rate_limits.POLYMARKET):
        bucket.acquire = no_wait
    out = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as client:
        for case in all_cases:
            quantity = case[5] // 100 if case[5] % 100 == 0 else case[5] / 100
            leg = {"action": case[3], "price": case[4] / 10_000}
            if case[0] == "kalshi":
                result = await live_orders.send_kalshi(client, KALSHI_KEY, case[1], leg, quantity, case[2], case[6] / 10_000,
                                                       fills_delay=0, tif=case[7])
            else:
                result = await live_orders.send_polymarket(client, PM_KEY, case[1], bool(case[2]), leg, quantity, case[6] / 10_000)
            out.append((round(result["limit_price"] * 10_000), captured[-1]))
    return out


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 400
    all_cases = cases(count)
    expected = asyncio.run(python_bodies(all_cases))
    lines = "".join(" ".join(map(str, c)) + "\n" for c in all_cases)
    run = subprocess.run(["docker", "run", "--rm", "-i", "-v", f"{repo}:/repo", "-w", "/repo/engine", "trading-engine-dev",
                          "./build/release/order_bodies"], input=lines, capture_output=True, text=True,
                         env={**__import__("os").environ, "MSYS_NO_PATHCONV": "1"}, check=True)
    got = [line.split(" ", 1) for line in run.stdout.splitlines()]
    bad = 0
    for case, (limit, body), (cpp_limit, cpp_body) in zip(all_cases, expected, got):
        if int(cpp_limit) != limit or json.loads(cpp_body) != body:
            bad += 1
            if bad <= 5:
                print("DIFFERENT", case, "\n  python", limit, body, "\n  c++   ", cpp_limit, cpp_body)
    print(f"{len(all_cases)} orders ({sum(c[0] == 'kalshi' for c in all_cases)} Kalshi), {len(got)} built in C++, {bad} different")
    sys.exit(1 if bad or len(got) != len(all_cases) else 0)


if __name__ == "__main__":
    main()
