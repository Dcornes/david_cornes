"""A backtest search (trading/backtest.py) run as a process of its own, at a low priority, so the trading
server's event loop never waits on it: the server starts it with the settings as they are, it writes
its progress and then its results to a JSON file (JOBS_DIR), and the Backtest tab reads that.

    python -m trading.backtest_job <job file>"""

import dataclasses
import json
import logging
import os
import pickle
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

JOBS_DIR = Path(__file__).resolve().parents[2] / ".cache" / "backtests"  # git-ignored
WRITE_SECONDS = 2.0
MAX_WORKERS = 8  # processes a search runs settings on (each holds every recording: about 1 GB with Bitcoin's)
_running: dict[str, subprocess.Popen] = {}


def path_of(job_id: str) -> Path:
    if not job_id or not all(c.isalnum() or c == "-" for c in job_id):
        raise ValueError("not a job id")
    return JOBS_DIR / f"{job_id}.json"


def write(path: Path, body: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, default=str))
    os.replace(tmp, path)


def start(params: dict, options, quantity: int) -> dict:
    """Start a search: `params` {recordings (ids, or None: all), families (or None), keys, count,
    fill_model, delays {place, cancel, hedge}}, with the settings and quantity as they are now."""
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    path = path_of(job_id)
    body = {"id": job_id, "state": "starting", "params": params, "options": dataclasses.asdict(options), "quantity": quantity,
            "started": time.time(), "done": 0, "total": None}
    write(path, body)
    env = os.environ | {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    _running[job_id] = subprocess.Popen([sys.executable, "-m", "trading.backtest_job", str(path)], env=env,
                                        creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return body


def read(job_id: str) -> dict:
    path = path_of(job_id)
    if not path.exists():
        raise KeyError(job_id)
    body = json.loads(path.read_text())
    process = _running.get(job_id)
    if body.get("state") in ("starting", "loading", "running") and (process is None or process.poll() is not None):
        body["state"] = "failed"
        body.setdefault("error", "the search stopped before it finished (the server restarted, or it was stopped)")
    return body


def jobs() -> list[dict]:
    """The searches run, newest first (without their results)."""
    if not JOBS_DIR.exists():
        return []
    found = []
    for path in sorted(JOBS_DIR.glob("*.json"), reverse=True)[:30]:
        try:
            body = read(path.stem)
        except (KeyError, ValueError, json.JSONDecodeError):
            continue
        found.append({k: body.get(k) for k in ("id", "state", "started", "finished", "done", "total", "params", "error")})
    return found


def stop(job_id: str) -> None:
    process = _running.pop(job_id, None)
    if process is not None and process.poll() is None:
        if os.name == "nt":  # its children too: a venv's python.exe is a launcher, the search (and its workers) under it
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            process.kill()
    path = path_of(job_id)
    if path.exists():
        body = json.loads(path.read_text())
        if body.get("state") not in ("done", "failed"):
            write(path, body | {"state": "failed", "error": "stopped"})


_worker: dict = {}


def _start_worker(units_path: str, options, quantity: int, fill_model: str, delays) -> None:
    with open(units_path, "rb") as f:
        units = pickle.load(f)
    _worker.update(units={u.key: u for u in units}, args=(options, quantity, fill_model, delays))


def _run(step: tuple):
    from trading import backtest

    key, values, want_trades = step
    options, quantity, fill_model, delays = _worker["args"]
    return backtest.run_unit(_worker["units"][key], options, values, quantity, fill_model, delays, want_trades)


def workers() -> int:
    return max(1, min(MAX_WORKERS, (os.cpu_count() or 2) - 2))


def main(path: Path) -> None:
    from app import db
    from trading import auto_trader, backtest

    db.use_dev_database()
    body = json.loads(path.read_text())
    params = body["params"]
    try:
        fields = {f.name for f in dataclasses.fields(auto_trader.Options)}
        options = auto_trader.Options(**{k: v for k, v in body["options"].items() if k in fields})
        write(path, body | {"state": "loading"})
        ids = params.get("recordings") or [r["id"] for r in backtest.recordings()]
        units = backtest.load(ids)
        if params.get("families"):
            units = [u for u in units if u.family in params["families"]]
        if not units:
            raise ValueError("nothing recorded in the groups picked")
        keys = [k for k in params.get("keys") or [] if k in backtest.SPACE] or list(backtest.SPACE)
        count = max(1, min(int(params.get("count") or 60), 500))
        delays = backtest.Delays(**(params.get("delays") or {}))
        body |= {"state": "running", "total": None, "done": 0,
                 "units": [{"key": u.key, "label": u.label, "family": u.family, "sub": u.sub, "ticks": len(u.ticks), "trades": u.trades}
                           for u in units]}
        write(path, body)
        last = [time.monotonic()]

        def progress(done: int, total: int) -> None:
            body["done"], body["total"] = done, total
            if time.monotonic() - last[0] >= WRITE_SECONDS:
                last[0] = time.monotonic()
                write(path, body)

        quantity, fill_model = int(body["quantity"]), params.get("fill_model") or "trades"
        units_path = path.with_suffix(".units")
        with open(units_path, "wb") as f:
            pickle.dump(units, f, protocol=pickle.HIGHEST_PROTOCOL)
        from concurrent.futures import ProcessPoolExecutor

        try:
            with ProcessPoolExecutor(workers(), initializer=_start_worker,
                                     initargs=(str(units_path), options, quantity, fill_model, delays)) as pool:
                def runner(steps: list[tuple]):
                    return pool.map(_run, steps, chunksize=max(1, min(64, len(steps) // (workers() * 8))))

                results = backtest.search(units, options, keys, count, quantity, fill_model, delays, progress, runner)
        finally:
            units_path.unlink(missing_ok=True)
        write(path, body | {"state": "done", "finished": time.time(), "results": results, "keys": keys,
                            "delays": dataclasses.asdict(delays)})
    except Exception as error:
        write(path, body | {"state": "failed", "finished": time.time(), "error": f"{error.__class__.__name__}: {error}",
                            "trace": traceback.format_exc()[-2000:]})


if __name__ == "__main__":
    main(Path(sys.argv[1]))
