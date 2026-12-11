"""Polymarket US's balance, against mocked replies: nothing here reaches the real exchange."""

import asyncio
import base64

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from trading import polymarket_us


def key() -> tuple[polymarket_us.PolymarketUSKey, ed25519.Ed25519PublicKey]:
    private = ed25519.Ed25519PrivateKey.generate()
    raw = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    # As polymarket.us gives it: base64 of the private key followed by the public key
    return polymarket_us.PolymarketUSKey("key-id", base64.b64encode(raw + public).decode()), private.public_key()


def test_requests_are_signed_with_timestamp_method_and_path() -> None:
    signer, public = key()
    headers = signer.signed("GET", "/v1/ws/private", now_ms=1765100000000)
    assert headers["X-PM-Access-Key"] == "key-id" and headers["X-PM-Timestamp"] == "1765100000000"
    public.verify(base64.b64decode(headers["X-PM-Signature"]), b"1765100000000GET/v1/ws/private")  # raises if wrong


def test_the_snapshot_and_updates_set_the_balance() -> None:
    signer, _ = key()
    seen: list = []
    snapshot = {"requestId": "balance", "accountBalancesSnapshot": {
        "balances": [{"currentBalance": 1000.0, "currency": "USD", "buyingPower": 850.0}]}}
    asyncio.run(polymarket_us.handle(snapshot, signer, seen.append))
    update = {"accountBalancesUpdate": {"balanceChange": {"afterBalance": {"currentBalance": 990.0, "buyingPower": 840.0},
                                                          "entryType": "LEDGER_ENTRY_TYPE_ORDER_EXECUTION"}}}
    asyncio.run(polymarket_us.handle(update, signer, seen.append))
    asyncio.run(polymarket_us.handle({"heartbeat": {}}, signer, seen.append))
    assert seen == [{"available": 850.0, "current": 1000.0}, {"available": 840.0, "current": 990.0}]


def test_an_update_without_buying_power_is_read_again_over_rest(monkeypatch) -> None:
    signer, _ = key()
    seen: list = []

    async def read(k, client=None):
        return {"available": 700.0, "current": 900.0}

    monkeypatch.setattr(polymarket_us, "read_balance", read)
    asyncio.run(polymarket_us.handle({"accountBalancesUpdate": {"balanceChange": {"afterBalance": {}}}}, signer, seen.append))
    assert seen == [{"available": 700.0, "current": 900.0}]


def test_the_rest_balance_is_signed_and_read() -> None:
    signer, _ = key()
    requests: list = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"balances": [{"currentBalance": 12.5, "currency": "USD", "buyingPower": 10}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    assert asyncio.run(polymarket_us.read_balance(signer, client)) == {"available": 10.0, "current": 12.5}
    assert requests[0].url.path == "/v1/account/balances" and requests[0].headers["X-PM-Signature"]


def test_an_error_message_ends_the_connection_so_it_reconnects() -> None:
    signer, _ = key()
    with pytest.raises(RuntimeError):
        asyncio.run(polymarket_us.handle({"request_id": "balance", "error": "bad key"}, signer, lambda b: None))


def test_nothing_runs_without_a_key(monkeypatch) -> None:
    for name in ("POLYMARKET_PUBLIC_KEY", "POLYMARKET_US_KEY_ID"):
        monkeypatch.delenv(name, raising=False)
    assert polymarket_us.key() is None
    asyncio.run(polymarket_us.follow_balance(lambda b: None, lambda m: None))  # returns at once


def test_an_account_with_no_balances_yet_has_nothing_available() -> None:
    assert polymarket_us.balance([]) == {"available": 0.0, "current": 0.0}
