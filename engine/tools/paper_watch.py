"""Run tools/paper_watch (in the trading-engine-dev container) on the pairs the local server lists
for a group (default BTC): market data and decisions only, no orders. Keys come from backend/.env into
the container's environment by name (never on a command line or in output).
Usage: python paper_watch.py [seconds] [edge in dollars] [group] [pairs]"""
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from dotenv import dotenv_values

repo = Path(__file__).resolve().parents[2]
seconds = sys.argv[1] if len(sys.argv) > 1 else "60"
edge = round(float(sys.argv[2]) * 10_000) if len(sys.argv) > 2 else 600
group = sys.argv[3] if len(sys.argv) > 3 else "BTC"
count = int(sys.argv[4]) if len(sys.argv) > 4 else 40
url = "http://localhost:8001/api/predictions/trading/extras?" + urllib.parse.urlencode({"group": group})
with urllib.request.urlopen(url, timeout=60) as response:
    pairs = [p for p in json.load(response) if not p.get("expired") and p.get("polymarket_market")][:count]
lines = [f"{p['id']} {p['polymarket_market']} {int(p['polymarket_is_yes'])} {p['fees']['Kalshi'] or 0.07} {p['fees']['Polymarket'] or 0.0695}"
         for p in pairs]
pairs_file = repo / "engine" / "build" / "pairs.txt"
pairs_file.write_text("\n".join(lines) + "\n")
names = ["KALSHI_PUBLIC_KEY", "KALSHI_PRIVATE_KEY", "KALSHI_API_KEY_ID", "POLYMARKET_PUBLIC_KEY", "POLYMARKET_PRIVATE_KEY",
         "POLYMARKET_US_KEY_ID", "POLYMARKET_US_SECRET_KEY"]
values = {k: v for k, v in dotenv_values(repo / "backend" / ".env").items() if k in names and v}
command = ["docker", "run", "--rm", *[a for k in values for a in ("-e", k)], "-v", f"{repo}:/repo", "-w", "/repo/engine",
           "trading-engine-dev", "./build/release/paper_watch", seconds, str(edge), "build/pairs.txt"]
sys.exit(subprocess.run(command, env={**os.environ, **values, "MSYS_NO_PATHCONV": "1"}).returncode)
