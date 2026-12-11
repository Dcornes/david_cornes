"""The prediction markets page's routes: the games' latest prices, and their stream.
"""

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.streaming import event_stream

from trading import broadcaster as bc

router = APIRouter(prefix="/api/predictions", tags=["predictions"])


@router.get("")
def latest() -> dict:
    """The games on show and each one's latest snapshot (none while prices aren't streaming)."""
    return {"games": bc.broadcaster.games(), "snapshots": list(bc.broadcaster.latest.values()), "status": bc.broadcaster.feeds}


@router.get("/stream")
async def stream() -> StreamingResponse:
    """Server-Sent Events, like /api/quotes/stream: a `games` event listing the games (with each
    platform's fee rate), a full
    snapshot of each game's contract, then `update` events with what changed, and `status`
    events with each platform's health."""
    return StreamingResponse(
        event_stream(bc.broadcaster),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
