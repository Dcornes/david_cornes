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

from app.db import migrate
from app.history_store import clear_old_prices

# Local secrets (e.g. Strava) from backend/.env; on Render they come from the environment.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


def local_pages_on() -> bool:
    """Whether to run the project pages (app/local_pages.py): only with LOCAL_PAGES=1, and never on
    Render (which sets RENDER). They're off the live site until each data provider's terms are
    known to allow them. Otherwise their code isn't even imported, so it can't connect to anything."""
    return os.environ.get("LOCAL_PAGES") == "1" and not os.environ.get("RENDER")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Bring the database up to date first (backend/migrations; nothing to do without DATABASE_URL).
    try:
        await asyncio.to_thread(migrate)
    except Exception:
        logging.getLogger(__name__).exception("Database migrations failed")
    tasks = [asyncio.create_task(clear_old_prices())]
    if local_pages_on():
        from app import local_pages

        tasks += local_pages.start()
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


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


if local_pages_on():
    from app import local_pages

    local_pages.add_routes(app)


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
