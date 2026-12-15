"""Run every language and design of the hot-path benchmark, check each made the Python reference's decisions
(same checksum), and write results/results.json and results/results.md.

  python run_all.py [events]        (build first: see README.md)

Don't run it while the auto trader is live: the threaded designs keep several cores at 100%.
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = str(HERE.parents[1] / "backend" / ".venv" / "Scripts" / "python.exe")
SINGLE = ["plain", "dod"]
THREADED = ["pipeline-block", "pipeline-spin", "sharded"]
RUNS = {
    "Python": (HERE / "python", [PY, "bench.py"], SINGLE + THREADED),
    "C++": (HERE / "cpp", [str(HERE / "cpp" / "build" / "bench.exe")], SINGLE + THREADED),
    "C#": (HERE / "csharp", [str(HERE / "csharp" / "bin" / "Release" / "net6.0" / "bench.exe")], SINGLE + THREADED),
    "Java": (HERE / "java", ["java", "-cp", "build", "Bench"], SINGLE),
    "JavaScript": (HERE / "js", ["node", "bench.mjs"], SINGLE),
    "Rust": (HERE / "rust", [str(HERE / "rust" / "target" / "release" / "hotpath.exe")], SINGLE + THREADED),
}
DESIGNS = {
    "plain": "Plain: string-keyed maps, objects per level, JSON built per order (like the bot today)",
    "dod": "Data-oriented: markets by number, books in flat int arrays, orders pre-built (only count/price/id filled in)",
    "pipeline-block": "Pipeline, blocking: a feed thread hands each update to a strategy thread over a queue that sleeps when empty",
    "pipeline-spin": "Pipeline, hot loop: the strategy thread spins on a lock-free ring, never sleeping",
    "sharded": "Sharded: 4 strategy threads, each owning a quarter of the markets (a loop per instrument group), shared order count",
}


def main() -> None:
    events = sys.argv[1] if len(sys.argv) > 1 else "200000"
    auto = subprocess.run(["curl", "-s", "localhost:8001/api/predictions/trading/auto"], capture_output=True, text=True).stdout
    if '"on":true' in auto.replace(" ", "") and '"mode":"live"' in auto.replace(" ", ""):
        raise SystemExit("The auto trader is on live: not running (the benchmarks would slow it).")
    results = []
    for language, (cwd, cmd, patterns) in RUNS.items():
        if not Path(cmd[0]).exists() and shutil.which(cmd[0]) is None:
            print(f"skip {language}: not built")
            continue
        for pattern in patterns:
            t0 = time.time()
            out = subprocess.run(cmd + [pattern, events], cwd=cwd, capture_output=True, text=True, timeout=1800)
            line = next((l for l in out.stdout.splitlines() if l.startswith("{")), None)
            if line is None:
                print(f"{language} {pattern}: failed\n{out.stderr[-2000:]}")
                continue
            r = json.loads(line) | {"lang": language}
            results.append(r)
            print(f"{language:10} {pattern:15} {r['ns_per_event']:>10.1f} ns/event  p50 {r['p50_ns']:>8} p99 {r['p99_ns']:>9} "
                  f"max {r['max_ns']:>10}  decisions {r['decisions']} {r['checksum']}  ({time.time() - t0:.0f}s)", flush=True)
    reference = next((r for r in results if r["lang"] == "Python" and r["pattern"] == "dod"), None)
    for r in results:
        r["matches"] = reference is not None and r["checksum"] == reference["checksum"]
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    write_markdown(results, events)


def us(ns: float) -> str:
    return f"{ns / 1000:,.2f}" if ns < 10_000 else f"{ns / 1000:,.0f}"


def write_markdown(results: list[dict], events: str) -> None:
    lines = [f"# Hot-path benchmark results ({events} recorded book updates)", "",
             "Times in microseconds (µs). Throughput: the whole replay's time divided by its updates (best of several runs; "
             "for sharded, fed as fast as it can take them). Latency: one update's handling (single-thread designs), or from "
             "the feed thread handing it over to its decision done (threaded designs, fed at 20,000 updates a second). "
             "Matches: the same decisions and order bytes as the Python reference.", ""]
    for pattern in DESIGNS:
        rows = [r for r in results if r["pattern"] == pattern]
        if not rows:
            continue
        lines += [f"## {DESIGNS[pattern]}", "", "| Language | µs per update | p50 | p99 | p99.9 | worst | Decisions | Matches |",
                  "|---|---:|---:|---:|---:|---:|---:|---|"]
        for r in sorted(rows, key=lambda r: r["ns_per_event"]):
            lines.append(f"| {r['language']} | {us(r['ns_per_event'])} | {us(r['p50_ns'])} | {us(r['p99_ns'])} | {us(r['p999_ns'])} | "
                         f"{us(r['max_ns'])} | {r['decisions']} | {'yes' if r['matches'] else 'NO'} |")
        lines.append("")
    (HERE / "results" / "results.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
