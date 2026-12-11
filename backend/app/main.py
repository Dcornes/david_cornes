import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import auth
from app.db import migrate, use_dev_database
from app.history_store import clear_old_prices
from app.http_clients import close_clients

# Local secrets (e.g. the database) from backend/.env; on Render they come from the environment.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
use_dev_database()  # DATABASE_URL_DEV locally, unless DATABASE_URL is set

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


# Each project page's own setting: "off" (or anything else, or nothing), "simulated" or "live".
PAGE_SETTINGS = {"markets": "MARKETS_PAGE", "predictions": "PREDICTIONS_PAGE", "ski": "SKI_PAGE"}
SIMULATED_PAGES = {"markets", "predictions"}  # the pages that have a simulated mode


def page_modes() -> dict[str, str]:
    """How each project page is on; pages that are off aren't listed.

    - simulated: the website makes up prices from made-up exchanges in the browser. The backend
      does nothing for it (none of the page's code is imported).
    - live: real data, from app/local_pages.py, locally or on the live site.
    """
    modes = {}
    for page, setting in PAGE_SETTINGS.items():
        mode = os.environ.get(setting, "").strip().lower()
        if (mode == "simulated" and page in SIMULATED_PAGES) or mode == "live":
            modes[page] = mode
    return modes


def live_pages() -> list[str]:
    """The pages running with real data (app/local_pages.py). Their code is only imported if so.
    The live site's trading screen (TRADING_PAGE=live, behind signing in) runs the prediction
    markets' code even while their public page is simulated or off."""
    pages = [page for page, mode in page_modes().items() if mode == "live"]
    if trading_page() and "predictions" not in pages:
        pages.append("predictions")
    return pages


def trading_page() -> bool:
    """TRADING_PAGE=live on the live site (see app/auth.py and paper_trading.enabled)."""
    return os.environ.get("TRADING_PAGE", "").strip().lower() == "live"


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Bring the database up to date first (backend/migrations; nothing to do without DATABASE_URL).
    try:
        await asyncio.to_thread(migrate)
    except Exception:
        logging.getLogger(__name__).exception("Database migrations failed")
    tasks = [asyncio.create_task(clear_old_prices())]
    if pages := live_pages():
        from app import local_pages

        tasks += local_pages.start(pages)
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await close_clients()
    from trading import order_sender

    await asyncio.to_thread(order_sender.stop)  # finish any orders on their way first


app = FastAPI(title="API", lifespan=lifespan)

# Allow the Angular dev server to call the API directly (the dev proxy also covers this).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:4200"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


MODES = page_modes()  # read once, like the routes below
if os.environ.get("RENDER") and trading_page():
    MODES["trading"] = "live"  # the trading screen, behind signing in (no link to it anywhere)

@app.get("/api/pages")
def pages() -> dict[str, str]:
    """How each project page is on (see page_modes), so the website only shows those, and knows
    which to simulate. Pages that are off aren't listed: {} when they're all off."""
    return MODES


if pages_live := live_pages():
    from app import local_pages

    local_pages.add_routes(app, pages_live)
    if "predictions" in pages_live:
        app.include_router(auth.router)  # signing in guards the trading routes, so it comes with them


class SPAStaticFiles(StaticFiles):
    """Serves the Angular app; unknown paths like /markets get index.html so the router can handle them.

    index.html is sent with Cache-Control: no-cache so browsers check for a new version
    after each deploy (otherwise a cached copy can point to scripts that no longer exist).
    The scripts themselves have content hashes in their names, so they can be cached.
    """

    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as error:
            # Missing files (e.g. an old main-ABC123.js) stay 404s; only page routes get the app.
            if error.status_code != 404 or scope["path"].startswith("/api/") or Path(path).suffix:
                raise
            response = await super().get_response("index.html", scope)
        if response.media_type == "text/html":
            response.headers["Cache-Control"] = "no-cache"
        return response


# In production the built Angular app is served from here. Mounted last so /api routes win.
static_dir = Path(os.environ.get("STATIC_DIR", Path(__file__).parents[2] / "frontend/dist/frontend/browser"))
if static_dir.is_dir():
    app.mount("/", SPAStaticFiles(directory=static_dir, html=True), name="frontend")
