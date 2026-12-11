"""The exchanges' rate limits and the order sender's thread, against mocked exchanges only."""

import asyncio
import threading
import time

import httpx

from app import rate_limits
from trading import order_sender
from app.rate_limits import TokenBucket


def test_orders_beyond_the_bucket_wait_their_turn() -> None:
    bucket = TokenBucket("test", rate=100, capacity=20)  # 2 orders at 10 tokens, then 10 a second

    async def place(count: int) -> list[float]:
        return await asyncio.gather(*(bucket.acquire(10) for _ in range(count)))

    waits = sorted(asyncio.run(place(4)))
    assert waits[0] < 0.01 and waits[1] < 0.01  # the bucket's two
    assert 0.08 < waits[2] < 0.15 and 0.18 < waits[3] < 0.25  # then one every 0.1 s, in turn


def test_a_read_leaves_room_for_orders() -> None:
    bucket = TokenBucket("test", rate=1, capacity=5)
    assert bucket.try_take(1, reserve=4) == 0  # 5 -> 4, leaving 4
    assert bucket.try_take(1, reserve=4) > 0  # would leave 3: waits
    assert bucket.reserve(1) == 0  # an order still goes at once


def test_a_429_holds_everyone_back() -> None:
    bucket = TokenBucket("test", rate=10, capacity=10)
    bucket.back_off(0.5)
    assert 0.5 < bucket.reserve(1) < 0.65


def test_a_429_is_tried_again_after_a_pause() -> None:
    answers = iter([429, 201])
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(next(answers), json={})

    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await rate_limits.limited(client, TokenBucket("test", 100, 100), "POST", "https://x.test/o",
                                             lambda: {"sig": str(len(seen))}, retries=(0.05,), json={})

    started = time.monotonic()
    response = asyncio.run(go())
    assert response.status_code == 201 and len(seen) == 2
    assert seen[0].headers["sig"] == "0" and seen[1].headers["sig"] == "1"  # signed afresh
    assert time.monotonic() - started >= 0.04


def test_without_retries_left_the_429_is_the_answer() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={})

    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await rate_limits.limited(client, TokenBucket("test", 100, 100), "GET", "https://x.test", dict)

    assert asyncio.run(go()).status_code == 429


def test_jobs_run_on_the_senders_own_thread_from_any_thread() -> None:
    sender = order_sender.OrderSender(warm_seconds=None)
    threads: list[str] = []

    async def job(client: httpx.AsyncClient) -> str:
        threads.append(threading.current_thread().name)
        return "sent"

    try:
        from_main = sender.submit(job).result(5)
        from_other: list = []
        other = threading.Thread(target=lambda: from_other.append(sender.submit(job).result(5)))
        other.start()
        other.join(5)
        assert (from_main, from_other) == ("sent", ["sent"])
        assert threads == ["order-sender", "order-sender"]
    finally:
        sender.stop()
    assert not sender.running


def test_a_failing_job_reaches_whoever_queued_it() -> None:
    sender = order_sender.OrderSender(warm_seconds=None)

    async def job(client: httpx.AsyncClient) -> None:
        raise ValueError("refused")

    try:
        error = sender.submit(job).exception(5)
    finally:
        sender.stop()
    assert isinstance(error, ValueError)


def test_stop_finishes_the_orders_already_queued() -> None:
    sender = order_sender.OrderSender(warm_seconds=None)

    async def slow(client: httpx.AsyncClient) -> str:
        await asyncio.sleep(0.2)
        return "done"

    future = sender.submit(slow)
    sender.stop()
    assert future.result(0) == "done"


def test_a_fill_is_sent_on_a_copy_and_the_answers_copied_back(monkeypatch) -> None:
    sender = order_sender.OrderSender(warm_seconds=None)
    fill = {"trade_id": "t-1", "legs": [{"platform": "Kalshi", "status": "sending"}]}

    async def send(sent, instruments, key, client):
        sent["legs"][0].update(status="filled", quantity=10.0)
        return sent

    monkeypatch.setattr(order_sender.live_orders, "send", send)
    try:
        sent = sender.send_fill(fill, {}, None).result(5)
    finally:
        sender.stop()
    assert fill["legs"][0]["status"] == "sending"  # untouched while it was being sent
    order_sender.apply_legs(fill, sent)
    assert fill["legs"][0] == {"platform": "Kalshi", "status": "filled", "quantity": 10.0}


def test_unsigned_kalshi_requests_go_through_the_public_bucket(monkeypatch) -> None:
    bucket = TokenBucket("test", rate=1000, capacity=1000)
    monkeypatch.setattr(rate_limits, "KALSHI_PUBLIC", bucket)
    answers = iter([429, 200, 200])

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(answers), json={})

    async def go() -> None:
        async with rate_limits.public_client(transport=httpx.MockTransport(handle)) as client:
            await client.get("https://api.elections.kalshi.com/trade-api/v2/markets")  # 429: holds them back
            await client.get("https://api.elections.kalshi.com/trade-api/v2/events", headers={"KALSHI-ACCESS-KEY": "k"})
            await client.get("https://example.test/")

    asyncio.run(go())
    assert bucket.tokens < 0  # took one, then the 429 emptied it; the signed and other-host requests took none
