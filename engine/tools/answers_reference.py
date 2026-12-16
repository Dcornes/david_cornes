"""Check the engine's reading of exchange answers (tools/order_answers) against the Python bot's own
send_kalshi / send_polymarket, on random answers from an in-memory fake exchange (httpx.MockTransport:
nothing goes over the network; keys are RFC 8032's published test key).
Usage: python answers_reference.py [cases]"""
import asyncio
import base64
import json
import os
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
TYPES = ["EXECUTION_TYPE_NEW", "EXECUTION_TYPE_FILL", "EXECUTION_TYPE_PARTIAL_FILL", "EXECUTION_TYPE_CANCELED",
         "EXECUTION_TYPE_EXPIRED", "EXECUTION_TYPE_REJECTED", None]
STATES = ["ORDER_STATE_NEW", "ORDER_STATE_PARTIALLY_FILLED", "ORDER_STATE_FILLED", "ORDER_STATE_CANCELED",
          "ORDER_STATE_REJECTED", "ORDER_STATE_EXPIRED", "ORDER_STATE_PENDING_NEW", None]


async def no_wait(*_args, **_kwargs) -> None:
    return None


def maybe_number(rng: random.Random, value: float):
    return rng.choice([value, f"{value}", f"{value:.4f}", {"value": f"{value}", "currency": "USD"}, None, "x"])


def kalshi_case(rng: random.Random) -> dict:
    roll = rng.random()
    if roll < 0.1:
        return {"status": rng.choice([400, 403, 500]), "body": json.dumps({"error": {"code": "bad", "message": "nope"}})}
    if roll < 0.15:
        return {"status": 200, "body": "<html>oops</html>"}
    body = {"order_id": rng.choice(["ord-1", None, ""])}
    fill = rng.choice([0, 1, 2, 3, 1.5, "3.00", "0", "2.50", None, "x"])
    if fill is not None:
        body["fill_count"] = fill
    if rng.random() < 0.8:
        body["average_fill_price"] = rng.choice([0.41, "0.4150", "0.5", None, "x"])
    if rng.random() < 0.8:
        body["average_fee_paid"] = rng.choice([0.0123, "0.0175", "0", None])
    return {"status": 200, "body": json.dumps(body)}


def polymarket_case(rng: random.Random) -> dict:
    roll = rng.random()
    if roll < 0.08:
        return {"status": rng.choice([400, 500]), "body": json.dumps({"code": 3, "message": "invalid"})}
    if roll < 0.12:
        return {"status": 200, "body": "not json"}
    if roll < 0.17:
        return {"status": 200, "body": json.dumps({"id": "pm-1"})}
    if roll < 0.2:
        return {"status": 200, "body": json.dumps({"id": "pm-1", "executions": None})}
    executions = []
    for _ in range(rng.randint(0, 4)):
        e = {}
        if (t := rng.choice(TYPES)) is not None:
            e["type"] = t
        qty_key = rng.choice(["lastShares", "quantity", "qty", None])
        if qty_key:
            e[qty_key] = maybe_number(rng, rng.choice([1, 2, 0.5, 3]))
        px_key = rng.choice(["lastPx", "price", "px", None])
        if px_key:
            e[px_key] = maybe_number(rng, rng.choice([0.41, 0.405, 0.6, 0.3333]))
        order = {}
        if (s := rng.choice(STATES)) is not None:
            order["state"] = s
        if rng.random() < 0.4:
            order["avgPx"] = maybe_number(rng, rng.choice([0.42, 0.5]))
        if rng.random() < 0.8:
            e["order"] = order
        e["orderRejectReason"] = rng.choice(["ORD_REJECT_REASON_EXCHANGE_OPTION", "ORD_REJECT_REASON_INSUFFICIENT_FUNDS",
                                             "ORD_REJECT_REASON_UNDEFINED", ""])
        e["unsolicitedCancelReason"] = rng.choice(["UNSOLICITED_CXL_REASON_UNDEFINED", "UNSOLICITED_CXL_REASON_SELF_TRADE", ""])
        if rng.random() < 0.4:
            e["text"] = rng.choice(["", "  market closed ", "undefined", "Null", "price out of range"])
        if rng.random() < 0.5:
            e["commissionNotionalCollected"] = maybe_number(rng, rng.choice([0.01, 0.0175, 0.0]))
        executions.append(e)
    return {"status": 200, "body": json.dumps({"id": rng.choice(["pm-1", None]), "executions": executions})}


def cases(count: int) -> list[dict]:
    rng = random.Random(11)
    out = []
    for i in range(count):
        case = kalshi_case(rng) if i % 2 else polymarket_case(rng)
        case |= {"exchange": "kalshi" if i % 2 else "polymarket", "quantity": rng.choice([1, 2, 3, 2.5]), "is_yes": rng.random() < 0.5}
        out.append(case)
    return out


async def python_results(all_cases: list[dict]) -> list[dict]:
    current: dict = {}

    def exchange(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(current["status"], content=current["body"].encode())
        return httpx.Response(200, json={})

    for bucket in (rate_limits.KALSHI_WRITE, rate_limits.POLYMARKET):
        bucket.acquire = no_wait
    out = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as client:
        for case in all_cases:
            current.clear()
            current.update(case)
            leg = {"action": "buy", "price": 0.4}
            if case["exchange"] == "kalshi":
                r = await live_orders.send_kalshi(client, KALSHI_KEY, "KXTEST", leg, case["quantity"], "c", 0.0, fills_delay=0)
            else:
                r = await live_orders.send_polymarket(client, PM_KEY, "test-market", case["is_yes"], leg, case["quantity"], 0.0)
            out.append({"status": r["status"], "quantity": r.get("quantity", 0.0), "price": r.get("price"), "fee": r.get("fee"),
                        "order_id": r.get("exchange_order_id") or "", "message": r.get("message") or ""})
    return out


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    all_cases = cases(count)
    expected = asyncio.run(python_results(all_cases))
    run = subprocess.run(["docker", "run", "--rm", "-i", "-v", f"{repo}:/repo", "-w", "/repo/engine", "trading-engine-dev",
                          "./build/release/order_answers"], input="".join(json.dumps(c) + "\n" for c in all_cases),
                         capture_output=True, text=True, env={**os.environ, "MSYS_NO_PATHCONV": "1"}, check=True)
    got = [json.loads(line) for line in run.stdout.splitlines()]
    bad = 0
    for case, want, have in zip(all_cases, expected, got):
        if want != have:
            bad += 1
            if bad <= 6:
                print("DIFFERENT", json.dumps(case)[:400], "\n  python", want, "\n  c++   ", have)
    statuses = {}
    for want in expected:
        statuses[want["status"]] = statuses.get(want["status"], 0) + 1
    print(f"{len(all_cases)} answers {statuses}, {len(got)} read in C++, {bad} different")
    sys.exit(1 if bad or len(got) != len(all_cases) else 0)


if __name__ == "__main__":
    main()
