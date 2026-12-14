import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from prediction_markets import books, kalshi_ws, polymarket_ws


def test_levels_track_sizes_and_drop_empty_ones() -> None:
    levels = books.Levels()
    levels.replace([("0.52", "100"), ("0.51", "50")])
    levels.add("0.52", "-100")  # all taken
    levels.add("0.53", "0.1")
    levels.add("0.53", "0.2")
    assert levels.highest() == (0.53, 0.3)  # sizes rounded to cents, no float noise
    assert levels.lowest() == (0.51, 50.0)
    levels.set("0.51", "0")
    assert levels.lowest() == (0.53, 0.3)


def test_kalshi_yes_ask_is_one_minus_the_best_no_bid() -> None:
    book = kalshi_ws.YesBook()
    book.yes.replace([["0.5100", "300.00"], ["0.5200", "120.00"]])
    book.no.replace([["0.4700", "80.00"], ["0.4600", "500.00"]])
    assert book.quote() == {"bid": 0.52, "bid_quantity": 120.0, "ask": 0.53, "ask_quantity": 80.0}


def private_key_text(key, pem: bool) -> str:
    der = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    if pem:
        return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption()).decode()
    return base64.b64encode(der).decode()  # just the text between the PEM lines


def test_kalshi_signs_the_handshake_with_ed25519_or_rsa_keys_in_either_format() -> None:
    for key in (ed25519.Ed25519PrivateKey.generate(), rsa.generate_private_key(public_exponent=65537, key_size=2048)):
        for pem in (True, False):
            signer = kalshi_ws.KalshiKey("key-id", private_key_text(key, pem))
            headers = signer.headers(now_ms=1_700_000_000_000)
            assert headers["KALSHI-ACCESS-KEY"] == "key-id"
            assert headers["KALSHI-ACCESS-TIMESTAMP"] == "1700000000000"
            signature = base64.b64decode(headers["KALSHI-ACCESS-SIGNATURE"])
            message = b"1700000000000GET/trade-api/ws/v2"
            if isinstance(key, ed25519.Ed25519PrivateKey):
                key.public_key().verify(signature, message)  # raises if wrong
            else:
                from cryptography.hazmat.primitives import hashes
                from cryptography.hazmat.primitives.asymmetric import padding
                key.public_key().verify(signature, message, padding.PSS(
                    mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())


def test_kalshi_key_from_env_accepts_either_id_name(monkeypatch) -> None:
    text = private_key_text(ed25519.Ed25519PrivateKey.generate(), pem=False)
    monkeypatch.delenv("KALSHI_API_KEY_ID", raising=False)
    monkeypatch.setenv("KALSHI_PUBLIC_KEY", "abc")
    monkeypatch.setenv("KALSHI_PRIVATE_KEY", text)
    assert kalshi_ws.KalshiKey.from_env().key_id == "abc"
    monkeypatch.delenv("KALSHI_PRIVATE_KEY")
    assert kalshi_ws.KalshiKey.from_env() is None


def test_polymarket_book_then_price_changes() -> None:
    found: dict[str, polymarket_ws.TokenBook] = {}
    changed = polymarket_ws.apply(found, {
        "event_type": "book", "asset_id": "t1",
        "bids": [{"price": "0.52", "size": "100"}, {"price": "0.53", "size": "40"}],
        "asks": [{"price": "0.55", "size": "10"}, {"price": "0.54", "size": "20"}]})
    assert changed == ["t1"]
    assert found["t1"].quote() == {"bid": 0.53, "bid_quantity": 40.0, "ask": 0.54, "ask_quantity": 20.0}
    changed = polymarket_ws.apply(found, {"event_type": "price_change", "price_changes": [
        {"asset_id": "t1", "price": "0.53", "size": "0", "side": "BUY"},  # the best bid is gone
        {"asset_id": "t1", "price": "0.54", "size": "25", "side": "SELL"},
        {"asset_id": "other", "price": "0.1", "size": "5", "side": "BUY"},  # no book yet: ignored
    ]})
    assert changed == ["t1", "t1"]
    assert found["t1"].quote() == {"bid": 0.52, "bid_quantity": 100.0, "ask": 0.54, "ask_quantity": 25.0}


class _Waiting:
    """A websocket with every message already waiting: iterating it never suspends on its own."""

    def __init__(self, messages: list[str]) -> None:
        self.messages = messages

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send(self, _text: str) -> None:
        return None

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if not self.messages:
            raise StopAsyncIteration
        return self.messages.pop(0)


def test_a_burst_of_waiting_messages_lets_everything_else_run_between_them(monkeypatch) -> None:
    import asyncio
    import json

    from prediction_markets import polymarket_us

    def run(stream, messages):
        monkeypatch.setattr(kalshi_ws.websockets, "connect", lambda *a, **k: _Waiting(list(messages)))  # the one module both use
        turns, seen = [0], []

        async def other() -> None:  # what waits behind a burst: a cancel, an order's reply, the heartbeat
            while True:
                turns[0] += 1
                await asyncio.sleep(0)

        async def main() -> None:
            task = asyncio.ensure_future(other())
            await asyncio.sleep(0)
            await stream(seen, turns)
            task.cancel()
        asyncio.run(main())
        return seen

    kalshi = [json.dumps({"type": "orderbook_snapshot", "sid": 1, "seq": 1, "msg": {"market_ticker": "KX-A", "yes_dollars_fp": [["0.40", "5"]], "no_dollars_fp": [["0.55", "5"]]}})] + \
        [json.dumps({"type": "orderbook_delta", "sid": 1, "seq": n, "msg": {"market_ticker": "KX-A", "side": "yes", "price_dollars": "0.40", "delta_fp": "1"}}) for n in range(2, 6)]
    key = type("Key", (), {"headers": lambda self: {}, "signed": lambda self, *a: {}})()
    seen = run(lambda out, turns: kalshi_ws.stream(key, ["KX-A"], lambda t, q: out.append(turns[0])), kalshi)
    assert len(seen) == 5 and all(b > a for a, b in zip(seen, seen[1:]))  # the other task ran between every two

    poly = [json.dumps({"marketData": {"marketSlug": "m", "bids": [], "offers": []}}) for _ in range(4)]
    seen = run(lambda out, turns: polymarket_us.stream(key, ["m"], lambda m, b: out.append(turns[0])), poly)
    assert len(seen) == 4 and all(b > a for a, b in zip(seen, seen[1:]))


def test_the_price_streams_ask_for_uncompressed_messages(monkeypatch) -> None:
    """Decompressing every message on the event loop was the server's biggest stall (2026-12-14)."""
    import asyncio

    from prediction_markets import polymarket_us, polymarket_ws

    asked = []

    def connect(*a, **k):
        asked.append(k.get("compression", "default"))
        return _Waiting([])

    monkeypatch.setattr(kalshi_ws.websockets, "connect", connect)
    key = type("Key", (), {"headers": lambda self: {}, "signed": lambda self, *a: {}})()
    asyncio.run(kalshi_ws.stream(key, ["KX-A"], lambda t, q: None))
    asyncio.run(polymarket_us.stream(key, ["m"], lambda m, b: None))
    asyncio.run(polymarket_ws.stream(["t"], lambda t, q: None))
    assert asked == [None, None, None]
