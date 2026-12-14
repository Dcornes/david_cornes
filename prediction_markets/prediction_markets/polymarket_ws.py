"""Polymarket's live order books over its public market websocket (no account needed).

Subscribing to tokens sends each one's full book ("book"), then level changes ("price_change":
a level's new size, 0 removing it; BUY is the bid side, SELL the ask side). The server wants a
"PING" text every 10 seconds.
"""

import asyncio
import contextlib
import json
from collections.abc import Callable

import websockets

from . import tls
from .books import Levels, quote

URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
PING_SECONDS = 10


class TokenBook:
    def __init__(self) -> None:
        self.bids, self.asks = Levels(), Levels()

    def quote(self) -> dict:
        return quote(self.bids.highest(), self.asks.lowest())

    def depth(self, count: int) -> dict:
        """The best `count` bids (highest first) and asks (lowest first), as (price, quantity)."""
        return {"bids": self.bids.top(count, highest=True), "asks": self.asks.top(count, highest=False)}


def apply(books: dict[str, TokenBook], event: dict) -> list[str]:
    """Apply one message's event to the books; the tokens whose book changed."""
    kind = event.get("event_type")
    if kind == "book":
        book = books.setdefault(event["asset_id"], TokenBook())
        book.bids.replace((level["price"], level["size"]) for level in event.get("bids", []))
        book.asks.replace((level["price"], level["size"]) for level in event.get("asks", []))
        return [event["asset_id"]]
    if kind == "price_change":
        changed = []
        for change in event.get("price_changes", []):
            book = books.get(change["asset_id"])
            if book is None:
                continue  # no snapshot yet; the book message will bring it
            (book.bids if change["side"] == "BUY" else book.asks).set(change["price"], change["size"])
            changed.append(change["asset_id"])
        return changed
    return []


async def stream(tokens: list[str], on_quote: Callable[[str, dict], None], url: str = URL) -> None:
    """Call on_quote(token, quote) whenever a token's book changes; the quote's "book" is its
    TokenBook, for the levels beyond the best ones. Returns or raises when the
    connection ends (the caller reconnects)."""
    books: dict[str, TokenBook] = {}
    async with websockets.connect(url, ssl=tls.context(), compression=None) as ws:  # uncompressed (kalshi_ws.stream)
        await ws.send(json.dumps({"assets_ids": tokens, "type": "market"}))

        async def ping() -> None:
            while True:
                await asyncio.sleep(PING_SECONDS)
                await ws.send("PING")

        pinger = asyncio.create_task(ping())
        try:
            async for raw in ws:
                if raw == "PONG":
                    continue
                message = json.loads(raw)
                for event in message if isinstance(message, list) else [message]:
                    for token in dict.fromkeys(apply(books, event)):
                        on_quote(token, {**books[token].quote(), "book": books[token]})
        finally:
            pinger.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pinger
