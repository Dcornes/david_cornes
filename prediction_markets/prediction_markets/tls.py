"""One TLS setup for every websocket. websockets builds a new one (loading the trusted certificates,
about 45 ms, blocking the event loop) for each connection unless given one, and the feeds reconnect often."""

import functools
import ssl


@functools.cache
def context() -> ssl.SSLContext:
    return ssl.create_default_context()
