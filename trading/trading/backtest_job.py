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
import threading
import time
import traceback
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

JOBS_DIR = Path(__file__).resolve().parents[2] / ".cache" / "backtests"  # git-ignored
WRITE_SECONDS = 2.0
MAX_WORKERS = 8  # processes a search runs settings on (each holds every recording: about 2 GB with Bitcoin's)
BEAT_SECONDS = 5.0  # a running search touches its beat file this often
STALE_SECONDS = 30.0  # and is taken as gone (killed, the computer restarted) after this long without
_running: dict[str, subprocess.Popen] = {}  # started by this server process (a restart forgets them: the beat file doesn't)


def path_of(job_id: str) -> Path:
    if not job_id or not all(c.isalnum() or c == "-" for c in job_id):
        raise ValueError("not a job id")
    return JOBS_DIR / f"{job_id}.json"


def write(path: Path, body: dict, tries: int = 40) -> None:
    """Write a file whole (readers never see half of it). On Windows the swap is refused while the server
    happens to be reading the file (the tab asks every 2 s): tried again for a couple of seconds."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, default=str))
    for attempt in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.05)


ACTIVE = ("starting", "loading", "running")
_pump_lock = threading.Lock()


def start(params: dict, options, quantity: int, note: str = "") -> dict:
    """Ask for a search: `params` {recordings (ids, or None: all), families (or None), keys, count,
    fill_model, delays {place, cancel, hedge}, workers}, with the settings and quantity as they are now.
    It starts at once if its workers are free; else it's queued (state "queued") and pump starts it once
    they are, in the order asked for. Returns it as kept."""
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    now = time.time()
    body = {"id": job_id, "state": "queued", "params": params, "options": dataclasses.asdict(options), "quantity": quantity,
            "queued_at": now, "started": now, "done": 0, "total": None}
    write(path_of(job_id), body)
    if note:
        set_note(job_id, note)
    pump()
    return read(job_id) | {"note": note_of(job_id)}


def limit_path() -> Path:
    return JOBS_DIR / "total-workers.setting"  # not .json: that is a search


def total_workers() -> int:
    """The most workers all searches use at once: as set on the Backtest tab, else workers() (all there are)."""
    try:
        return workers(json.loads(limit_path().read_text()).get("total"))
    except (OSError, ValueError, AttributeError):
        return workers()


def set_total_workers(total: int) -> int:
    """Set the most workers all searches use at once (clamped to 1..workers()); queued ones start if they fit now."""
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    kept = workers(total)
    write(limit_path(), {"total": kept})
    pump()
    return kept


def need_of(body: dict) -> int:
    """The workers a search takes: its own number, or the most, never more than the total allowed."""
    return min(workers((body.get("params") or {}).get("workers")), total_workers())


NOTE_LENGTH = 300


def note_of(job_id: str) -> str:
    """A search's description, as written on the Backtest tab ("" if none). Its own file: the search
    rewrites its .json as it runs, which would lose one kept there."""
    try:
        return path_of(job_id).with_suffix(".note").read_text(encoding="utf-8")
    except OSError:
        return ""


def set_note(job_id: str, note: str) -> str:
    """Describe a search (empty: no description). KeyError if there's no such search."""
    if not path_of(job_id).exists():
        raise KeyError(job_id)
    note = " ".join(note.split())[:NOTE_LENGTH]
    path = path_of(job_id).with_suffix(".note")
    if note:
        path.write_text(note, encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    return note


def used_workers() -> int:
    """The workers the searches going now hold (each its own number, or the most)."""
    used = 0
    for path in JOBS_DIR.glob("*.json") if JOBS_DIR.exists() else []:
        try:
            body = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if body.get("state") in ACTIVE and alive(body["id"]):
            used += need_of(body)
    return used


def queued() -> list[dict]:
    """The searches waiting for workers, oldest first."""
    found = []
    for path in JOBS_DIR.glob("*.json") if JOBS_DIR.exists() else []:
        try:
            body = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if body.get("state") == "queued":
            found.append(body)
    return sorted(found, key=lambda b: (b.get("queued_at") or 0, b["id"]))


def pump() -> list[str]:
    """Start the queued searches whose workers are free, in the order asked for: one that doesn't fit
    yet waits, and those behind it with it (first come, first served: a big search is never passed over
    for good). All of them share total_workers() at once. Returns the ids started."""
    with _pump_lock:
        free = total_workers() - used_workers()
        started = []
        for body in queued():
            need = need_of(body)
            if need > free:
                break
            if not claim(body["id"]):
                continue  # a search just ended took it on (main's chain): it's going already
            launch(body)
            free -= need
            started.append(body["id"])
        return started


def claim(job_id: str) -> bool:
    """Take a queued search on, once: the server's pump starting it, or a search that just ended running it
    next in its own process (main), whichever is first. False if it's taken already."""
    try:
        os.close(os.open(path_of(job_id).with_suffix(".claim"), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


def launch(body: dict) -> None:
    """Run a search: its own process, at a low priority."""
    job_id = body["id"]
    path = path_of(job_id)
    write(path, body | {"state": "starting", "started": time.time()})
    env = os.environ | {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    beat_of(path).write_text(str(time.time()))  # alive while it starts up
    process = _running[job_id] = subprocess.Popen([sys.executable, "-m", "trading.backtest_job", str(path)], env=env,
                                                  creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (JOBS_DIR / f"{job_id}.pid").write_text(str(process.pid))  # to stop it after a server restart


def beat_of(path: Path) -> Path:
    return path.with_suffix(".beat")


def alive(job_id: str) -> bool:
    """Whether its process is still going: started here and not ended, or touching its beat file."""
    process = _running.get(job_id)
    if process is not None and process.poll() is None:
        return True
    beat = beat_of(path_of(job_id))
    return beat.exists() and time.time() - beat.stat().st_mtime < STALE_SECONDS


def read(job_id: str) -> dict:
    path = path_of(job_id)
    if not path.exists():
        raise KeyError(job_id)
    for attempt in range(20):  # on Windows, refused while the search swaps in its newer file
        try:
            body = json.loads(path.read_text())
            break
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)
    if body.get("state") in ACTIVE and not alive(job_id):
        body["state"] = "failed"
        body.setdefault("error", "the search stopped before it finished (the server restarted, or it was stopped)")
    return body


SHOWN_JOBS = 100


def check_brief(result: dict) -> dict:
    """A robustness check in brief, for the list: the settings' net and fills, and its checks passed."""
    judged = [c for c in result.get("checks") or [] if c.get("ok") is not None]
    summary = result.get("summary") or {}
    return {"net": summary.get("net"), "fills": summary.get("fills"), "passed": sum(1 for c in judged if c["ok"]), "judged": len(judged)}


def headline(result: dict) -> dict:
    """A group's result in brief, for the list of searches: the current settings' and the suggestion's
    net and fills where searched, and how many settings the suggestion changes."""
    current, best = result.get("current") or {}, result.get("best") or {}
    return {"current_net": (current.get("train") or {}).get("net"), "best_net": (best.get("train") or {}).get("net"),
            "best_fills": (best.get("train") or {}).get("fills"), "changes": len(best.get("values") or {})}


def jobs() -> list[dict]:
    """The searches run, newest first: without their results, but with each group's in brief (headline)."""
    if not JOBS_DIR.exists():
        return []
    found = []
    for path in sorted(JOBS_DIR.glob("*.json"), reverse=True)[:SHOWN_JOBS]:
        try:
            body = read(path.stem)
        except (KeyError, ValueError, OSError):
            continue
        brief = {k: body.get(k) for k in ("id", "state", "started", "finished", "done", "total", "params", "error", "running_at", "queued_at", "data_from", "stage")}
        if (body.get("params") or {}).get("check"):
            brief["groups"] = {}  # not a search: no cards
            brief["check"] = check_brief((body.get("results") or {}).get("check") or {}) if body.get("results") else None
        else:
            brief["groups"] = {family: headline(r) for family, r in (body.get("results") or {}).items()}
        brief["note"] = note_of(path.stem)
        found.append(brief)
    return found


def remove(job_id: str) -> None:
    """Delete a finished (or failed) search's files. Raises KeyError if there's no such search, ValueError
    while it's running."""
    path = path_of(job_id)
    if not path.exists():
        raise KeyError(job_id)
    if read(job_id).get("state") in ACTIVE + ("queued",):
        raise ValueError("It's still running or queued: stop it first")
    for suffix in (".json", ".beat", ".pid", ".units", ".tmp", ".note", ".claim"):
        path.with_suffix(suffix).unlink(missing_ok=True)
    _running.pop(job_id, None)


def stop(job_id: str) -> None:
    path = path_of(job_id)
    process = _running.pop(job_id, None)
    pid_file = JOBS_DIR / f"{job_id}.pid"
    pid = process.pid if process is not None else int(pid_file.read_text()) if pid_file.exists() else None
    if pid is not None and (process is None or process.poll() is None) and alive(job_id):
        if os.name == "nt":  # its children too: a venv's python.exe is a launcher, the search (and its workers) under it
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif process is not None:
            process.kill()
        else:
            os.killpg(os.getpgid(pid), 9) if hasattr(os, "killpg") else os.kill(pid, 9)
    beat_of(path).unlink(missing_ok=True)
    if path.exists():
        body = json.loads(path.read_text())
        if body.get("state") == "queued" and not claim(job_id):  # taken on just now: stopped as it starts
            body = json.loads(path.read_text())
        if body.get("state") not in ("done", "failed"):
            write(path, body | {"state": "failed", "error": "taken off the queue" if body.get("state") == "queued" else "stopped"})
    pump()  # its workers are free

_worker: dict = {}


def _start_worker(units_path: str) -> None:
    with open(units_path, "rb") as f:
        units = pickle.load(f)
    _worker.update(units={u.key: u for u in units})


def _run(steps: list[tuple], args: tuple | None = None) -> list:
    """A batch of a search's steps (a unit under some settings), in a worker process. args: the search's
    (settings, quantity, fill model, order times), sent with each batch: a worker outlives its search (main's chain)."""
    from trading import backtest

    options, quantity, fill_model, delays = args or _worker["args"]
    return [backtest.run_unit(_worker["units"][key], options, values, quantity, fill_model, delays, want_trades, how[0] if how else None)
            for key, values, want_trades, *how in steps]


def recordings_for(found: list[dict], families: list[str] | None, skip_in_progress: bool = False) -> list[dict]:
    """The recordings a search on `families` needs (None: all): Bitcoin's only if Bitcoin is searched,
    the games' only if a sport is (loading Bitcoin's millions of rows for a football search took minutes).
    skip_in_progress: not a game still being recorded (Bitcoin's are kept: finished_units drops its open markets)."""
    from trading import auto_trader

    if skip_in_progress:
        found = [r for r in found if r["kind"] == "btc" or not r.get("in_progress")]
    if not families:
        return found

    btc = auto_trader.BTC_FAMILY in families
    subs = {f for f in families if f in auto_trader.BTC_GROUP_IDS}  # one of Bitcoin's groups alone: its recordings only
    games = any(f != auto_trader.BTC_FAMILY and f not in subs for f in families)
    return [r for r in found if ((btc or r.get("kalshi_id") in subs) if r["kind"] == "btc" else games)]


def finished_units(units: list, now: float) -> list:
    """Without Bitcoin markets that haven't closed yet (half recorded, on a recording still going)."""
    from trading import auto_trader

    return [u for u in units if u.family != auto_trader.BTC_FAMILY
            or all(m.settles is not None and m.settles <= now for m in u.markets.values())]


def seen_by(job_id: str | None) -> set[str] | None:
    """The units a search ran on (None: no such search, or no search given)."""
    if not job_id:
        return None
    try:
        units = read(job_id).get("units")
    except (KeyError, ValueError, OSError):
        return None
    return {u["key"] for u in units} if units else None


def _beat(paths: list[Path], stop: threading.Event) -> None:
    """Touch the beat file of the search running now (paths[0]: main moves it on along its chain)."""
    while not stop.wait(BEAT_SECONDS):
        try:
            beat_of(paths[0]).write_text(str(time.time()))
        except OSError:
            pass


def workers(requested: int | None = None) -> int:
    """Processes a search runs on: as many as asked for (fewer leave more CPU and memory to a live auto
    trader), at most MAX_WORKERS and two fewer than the computer's CPUs."""
    most = max(1, min(MAX_WORKERS, (os.cpu_count() or 2) - 2))
    return most if requested is None else max(1, min(most, int(requested)))


CHAIN_SECONDS = 2 * 3600  # recordings loaded this recently are used again for the next search queued


@dataclasses.dataclass
class Loaded:
    """What a search process has loaded, for the searches it runs next (main's chain): every unit of the
    recordings read, as loaded (before any search's own filters), and the workers holding them."""

    ids: set
    units: list
    at: float  # when they were read (epoch seconds): a market still going then is left out as in progress
    units_path: Path
    pool: object = None
    size: int = 0


def units_for(params: dict, loaded: "Loaded") -> list:
    """A search's units, from those loaded: its groups' (and a check's sub group's), without those still
    in progress when they were loaded if it skips them."""
    units = loaded.units
    if params.get("skip_in_progress", True):
        units = finished_units(units, loaded.at)
    if params.get("families"):
        units = in_families(units, params["families"])
    check = params.get("check")
    if check and check.get("sub"):
        units = [u for u in units if u.sub == check["sub"]]
    return units


def in_families(units: list, families: list[str]) -> list:
    """The units of `families`. One of Bitcoin's groups (btc_15m, ...) is a family of its own: its markets,
    searched and judged alone, its suggestion for it alone (the units are copies, renamed: the loaded stay)."""
    from trading import auto_trader

    out = []
    for u in units:
        if u.family in families:
            out.append(u)
        elif u.family == auto_trader.BTC_FAMILY and u.sub in families:
            out.append(dataclasses.replace(u, family=u.sub))
    return out


def needs(params: dict, listed: list[dict]) -> set:
    """The recordings a search reads."""
    return set(params.get("recordings") or [r["id"] for r in recordings_for(listed, params.get("families"), params.get("skip_in_progress", True))])


def take_next(loaded: "Loaded", listed: list[dict]) -> dict | None:
    """The search first in the queue, taken on here if it can run on what's loaded: its recordings all
    loaded, recently enough, and its workers free. Else None, and the server's pump starts it as usual."""
    waiting = queued()
    if not waiting or time.time() - loaded.at > CHAIN_SECONDS:
        return None
    body = waiting[0]  # first come, first served, as pump does
    if not needs(body.get("params") or {}, listed) <= loaded.ids:
        return None
    if need_of(body) > total_workers() - used_workers():
        return None
    return body if claim(body["id"]) else None


def main(path: Path) -> None:
    """Run the search in `path`; then, while the next one queued can run on the recordings loaded for it,
    that one too, here: its recordings aren't read again, and its workers are kept if it wants as many."""
    from app import db
    from trading import backtest

    db.use_dev_database()
    paths = [path]
    beating = threading.Event()
    threading.Thread(target=_beat, args=(paths, beating), daemon=True).start()
    loaded: Loaded | None = None
    try:
        body = json.loads(path.read_text())
        while True:
            ok, loaded = run(path, body, loaded)
            beat_of(path).unlink(missing_ok=True)
            if not ok or loaded is None:
                break
            try:
                listed = backtest.recordings()
                found = take_next(loaded, listed)
            except Exception:
                log.warning("Couldn't look for a search to run next", exc_info=True)
                found = None
            if found is None:
                break
            path = path_of(found["id"])
            body = found | {"state": "starting", "started": time.time(), "data_from": loaded.at}
            paths[0] = path
            beat_of(path).write_text(str(time.time()))
            (JOBS_DIR / f"{found['id']}.pid").write_text(str(os.getpid()))  # stopping it stops this process
            write(path, body)
    finally:
        beating.set()
        beat_of(paths[0]).unlink(missing_ok=True)
        if loaded is not None:
            if loaded.pool is not None:
                loaded.pool.shutdown(cancel_futures=True)
            loaded.units_path.unlink(missing_ok=True)


def run(path: Path, body: dict, loaded: "Loaded | None") -> tuple[bool, "Loaded | None"]:
    """One search (or robustness check), on `loaded` if given, else on recordings read now. Its results,
    or its error, written to its file. (whether it finished, what's loaded now)."""
    from concurrent.futures import ProcessPoolExecutor, as_completed

    from trading import auto_trader, backtest

    params = body["params"]
    try:
        fields = {f.name for f in dataclasses.fields(auto_trader.Options)}
        options = auto_trader.Options(**{k: v for k, v in body["options"].items() if k in fields})
        if loaded is None:
            write(path, body | {"state": "loading"})
            listed = backtest.recordings()
            ids = needs(params, listed)
            at = time.time()
            every = backtest.load(sorted(ids), {r["id"]: backtest.stamp_of(r) for r in listed})
            units_path = JOBS_DIR / f"host-{os.getpid()}.units"  # the workers read the units from it
            with open(units_path, "wb") as f:
                pickle.dump(every, f, protocol=pickle.HIGHEST_PROTOCOL)
            loaded = Loaded(ids, every, at, units_path)
        units = units_for(params, loaded)
        if not units:
            raise ValueError("nothing recorded in the groups picked")
        keys = [k for k in params.get("keys") or [] if k in backtest.SPACE] or list(backtest.SPACE)
        count = max(1, min(int(params.get("count") or 60), 500))
        delays = backtest.Delays(**(params.get("delays") or {}))
        body |= {"state": "running", "total": None, "done": 0, "running_at": time.time(),  # for the tab's time left
                 "units": [{"key": u.key, "label": u.label, "family": u.family, "sub": u.sub, "ticks": len(u.ticks), "trades": u.trades}
                           for u in units]}
        write(path, body)
        last = [time.monotonic()]

        def progress(done: int, total: int) -> None:
            body["done"], body["total"] = max(done, body.get("done") or 0), total  # the runner counts batches as they finish
            if time.monotonic() - last[0] >= WRITE_SECONDS:
                last[0] = time.monotonic()
                try:
                    write(path, body)
                except OSError:  # only the progress shown: written again at the next
                    log.warning("Couldn't write search %s's progress", path.stem, exc_info=True)

        quantity, fill_model = int(body["quantity"]), params.get("fill_model") or "trades"
        size = need_of(body)
        if loaded.pool is None or loaded.size != size:
            if loaded.pool is not None:
                loaded.pool.shutdown()
            loaded.pool = ProcessPoolExecutor(size, initializer=_start_worker, initargs=(str(loaded.units_path),))
            loaded.size = size
        pool, args = loaded.pool, (options, quantity, fill_model, delays)

        def runner(steps: list[tuple], args: tuple = args) -> list:
            """The steps' results in order, the batches spread over the workers; progress as each
            batch finishes, in whatever order (one slow batch doesn't hold the count back)."""
            size_ = max(1, min(64, len(steps) // (size * 8)))
            batches = [steps[i:i + size_] for i in range(0, len(steps), size_)]
            futures = {pool.submit(_run, batch, args): n for n, batch in enumerate(batches)}
            out: list = [None] * len(batches)
            base, finished = body.get("done") or 0, 0
            for future in as_completed(futures):
                n = futures[future]
                out[n] = future.result()
                finished += len(batches[n])
                progress(base + finished, body.get("total") or 0)
            return [result for batch in out for result in batch]

        check, mega = params.get("check"), params.get("mega")
        extra: dict = {}
        if mega:
            def stage(info: dict) -> None:
                body.update(stage=info | {"of": len(mega["sections"]) * int(mega.get("passes") or backtest.MEGA_PASSES) + 3},
                            done=0, total=None, running_at=time.time())  # each stage counts, and times, its own
                write(path, body)

            results, log = backtest.mega(
                units, options, mega["sections"], count, quantity, fill_model, delays, progress,
                lambda o: (lambda steps: runner(steps, (o, quantity, fill_model, delays))),
                int(mega.get("passes") or backtest.MEGA_PASSES), stage, params.get("range") or "normal")
            extra = {"mega": log}
        elif check:
            results = {"check": backtest.robustness(units, options, check.get("values") or {}, quantity, keys, fill_model, delays,
                                                    progress, runner, seen_by(check.get("source")))}
        else:
            spaces = backtest.spaces_for(params.get("range") or "normal", options, {u.family for u in units}, keys)
            results = backtest.search(units, options, keys, count, quantity, fill_model, delays, progress, runner, spaces)
        write(path, body | {"state": "done", "finished": time.time(), "results": results, "keys": keys,
                            "delays": dataclasses.asdict(delays)} | extra)
        return True, loaded
    except Exception as error:
        write(path, body | {"state": "failed", "finished": time.time(), "error": f"{error.__class__.__name__}: {error}",
                            "trace": traceback.format_exc()[-2000:]})
        return False, loaded


if __name__ == "__main__":
    main(Path(sys.argv[1]))
