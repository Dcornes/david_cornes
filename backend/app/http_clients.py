"""Shared HTTP clients, kept open while the app runs, so repeat requests to the same site reuse their
connections (no new DNS lookup or TLS handshake each time). One per User-Agent and timeout, since
those are set on the client and the fetching code (snow/, lifts/) just calls client.get.

Closed when the app shuts down (app/main.py).
"""

import asyncio

import httpx

from app import rate_limits

_clients: dict[tuple[str | None, float], httpx.AsyncClient] = {}
_loop: asyncio.AbstractEventLoop | None = None


def shared_client(user_agent: str | None = None, timeout: float = 20) -> httpx.AsyncClient:
    """The shared client for this User-Agent (None: httpx's own) and timeout (seconds)."""
    global _loop
    loop = asyncio.get_running_loop()
    if loop is not _loop:
        # A different event loop (the tests run several): the clients' connections belong to the old one.
        _clients.clear()
        _loop = loop
    key = (user_agent, timeout)
    if key not in _clients:
        headers = {"User-Agent": user_agent} if user_agent else None
        _clients[key] = rate_limits.client(timeout=timeout, headers=headers)
    return _clients[key]


async def close_clients() -> None:
    clients = list(_clients.values())
    _clients.clear()
    await asyncio.gather(*(client.aclose() for client in clients), return_exceptions=True)
