import asyncio

from app.http_clients import close_clients, shared_client


def test_clients_are_shared_per_user_agent_and_timeout_and_closed_at_the_end() -> None:
    async def run():
        a = shared_client("site", 20)
        assert shared_client("site", 20) is a
        assert shared_client("site", 30) is not a and shared_client(None, 20) is not a
        assert a.headers["User-Agent"] == "site" and a.timeout.read == 20
        await close_clients()
        assert a.is_closed and shared_client("site", 20) is not a
        await close_clients()
        return a

    first = asyncio.run(run())

    async def again():  # a new event loop gets new clients
        return shared_client("site", 20)

    assert asyncio.run(again()) is not first
