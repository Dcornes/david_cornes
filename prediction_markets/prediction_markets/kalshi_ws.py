"""Kalshi's live order books over its websocket (needs an API key: its id in KALSHI_API_KEY_ID,
or KALSHI_PUBLIC_KEY, and its private key in KALSHI_PRIVATE_KEY, as PEM or as the base64 text
between the PEM lines; RSA or Ed25519).

The connection is signed: the handshake carries the key id, the time in milliseconds and an
RSA-PSS (SHA-256) or Ed25519 signature of time + "GET" + path. Each market's book arrives as a snapshot of
"yes" bids and "no" bids (prices in dollars), then deltas. A yes contract's ask is the other
side of a no bid: buying yes at 1 - p matches someone bidding p for no.
"""

import asyncio
import base64
import json
import os
import time
from collections.abc import Callable

import websockets
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding

from . import tls
from .books import Levels, quote

URL = "wss://api.elections.kalshi.com/trade-api/ws/v2"
PATH = "/trade-api/ws/v2"


def load_private_key(text: str):
    """A private key from PEM, or from the base64 text alone (DER, as between the PEM lines)."""
    if text.startswith("-----BEGIN"):
        return serialization.load_pem_private_key(text.encode(), password=None)
    der = base64.b64decode("".join(text.split()) + "=" * (-len(text) % 4))
    return serialization.load_der_private_key(der, password=None)


class KalshiKey:
    """An API key id and its private key."""

    def __init__(self, key_id: str, private_key: str) -> None:
        self.key_id = key_id
        self.private_key = load_private_key(private_key)

    @classmethod
    def from_env(cls) -> "KalshiKey | None":
        """The key from the environment, or None if its id or private key is missing."""
        key_id = (os.environ.get("KALSHI_API_KEY_ID") or os.environ.get("KALSHI_PUBLIC_KEY") or "").strip()
        private_key = os.environ.get("KALSHI_PRIVATE_KEY", "").strip()
        return cls(key_id, private_key) if key_id and private_key else None

    def headers(self, now_ms: int | None = None) -> dict[str, str]:
        """The signed handshake headers."""
        return self.signed("GET", PATH, now_ms)

    def signed(self, method: str, path: str, now_ms: int | None = None) -> dict[str, str]:
        """Headers signing a request: `path` from /trade-api on, without its query string."""
        timestamp = str(now_ms if now_ms is not None else int(time.time() * 1000))
        message = (timestamp + method.upper() + path.split("?")[0]).encode()
        if isinstance(self.private_key, ed25519.Ed25519PrivateKey):
            signature = self.private_key.sign(message)
        else:
            signature = self.private_key.sign(
                message, padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())
        return {"KALSHI-ACCESS-KEY": self.key_id, "KALSHI-ACCESS-TIMESTAMP": timestamp,
                "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode()}


class YesBook:
    """One market's book: bids for yes and bids for no."""

    def __init__(self) -> None:
        self.yes, self.no = Levels(), Levels()
        self.at_ms: int | None = None  # Kalshi's own time on the book's last change (ts_ms), epoch ms

    def quote(self) -> dict:
        """The yes contract's best bid and ask (the ask is 1 minus the best no bid)."""
        no_bid = self.no.highest()
        ask = (round(1 - no_bid[0], 4), no_bid[1]) if no_bid else None
        return quote(self.yes.highest(), ask)

    def depth(self, count: int) -> dict:
        """The yes contract's best `count` bids (highest first) and asks (lowest first, each 1 minus
        a no bid), as (price, quantity)."""
        return {"bids": self.yes.top(count, highest=True),
                "asks": [(round(1 - p, 4), size) for p, size in self.no.top(count, highest=True)]}


async def stream(key: KalshiKey, tickers: list[str], on_quote: Callable[[str, dict], None], url: str = URL) -> None:
    """Call on_quote(market ticker, yes quote) whenever a market's book changes; the quote's "book"
    is the market's YesBook, for the levels beyond the best ones. Returns or raises
    when the connection ends (the caller reconnects); a missed delta raises too, since the book
    can't be trusted after a gap."""
    books: dict[str, YesBook] = {}
    last_seq: dict[int, int] = {}
    # uncompressed: decompressing every message on the event loop was the biggest of its stalls (2026-12-14)
    async with websockets.connect(url, additional_headers=key.headers(), ssl=tls.context(), compression=None) as ws:
        await ws.send(json.dumps({"id": 1, "cmd": "subscribe",
                                  "params": {"channels": ["orderbook_delta"], "market_tickers": tickers}}))
        async for raw in ws:
            message = json.loads(raw)
            kind, body = message.get("type"), message.get("msg") or {}
            if kind == "error":
                raise RuntimeError(f"Kalshi error {body.get('code')}: {body.get('msg')}")
            if kind not in ("orderbook_snapshot", "orderbook_delta"):
                continue
            sid, seq = message.get("sid"), message.get("seq")
            if kind == "orderbook_delta" and sid in last_seq and seq != last_seq[sid] + 1:
                raise RuntimeError(f"Kalshi order book skipped from {last_seq[sid]} to {seq}")
            last_seq[sid] = seq
            ticker = body["market_ticker"]
            book = books.setdefault(ticker, YesBook())
            if kind == "orderbook_snapshot":
                book.yes.replace(body.get("yes_dollars_fp") or [])
                book.no.replace(body.get("no_dollars_fp") or [])
            else:
                (book.yes if body["side"] == "yes" else book.no).add(body["price_dollars"], body["delta_fp"])
            book.at_ms = body.get("ts_ms") or book.at_ms
            on_quote(ticker, {**book.quote(), "book": book})
            # let everything else run between messages: with several waiting, the loop above would
            # otherwise handle a whole burst in one go, cancels and order replies waiting behind it
            await asyncio.sleep(0)
