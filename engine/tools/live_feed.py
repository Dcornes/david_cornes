"""Run tools/live_feed (in the trading-engine-dev container) on the most traded Bitcoin pairs the local
server lists: market data only, no orders. Keys come from backend/.env into the container's
environment (by name: their values never appear on a command line or in output).
Usage: python live_feed.py [seconds] [pairs]"""
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

from dotenv import dotenv_values

repo = Path(__file__).resolve().parents[2]
seconds = sys.argv[1] if len(sys.argv) > 1 else "30"
count = int(sys.argv[2]) if len(sys.argv) > 2 else 20
with urllib.request.urlopen("http://localhost:8001/api/predictions/trading/extras?group=BTC", timeout=30) as response:
    pairs = [p for p in json.load(response) if not p.get("expired")][:count]
tickers = ",".join(p["id"] for p in pairs)
slugs = ",".join(p["polymarket_market"] for p in pairs)
names = ["KALSHI_PUBLIC_KEY", "KALSHI_PRIVATE_KEY", "KALSHI_API_KEY_ID", "POLYMARKET_PUBLIC_KEY", "POLYMARKET_PRIVATE_KEY",
         "POLYMARKET_US_KEY_ID", "POLYMARKET_US_SECRET_KEY"]
values = {k: v for k, v in dotenv_values(repo / "backend" / ".env").items() if k in names and v}
env = {**os.environ, **values, "MSYS_NO_PATHCONV": "1"}
command = ["docker", "run", "--rm", *[a for k in values for a in ("-e", k)], "-v", f"{repo}:/repo", "-w", "/repo/engine",
           "trading-engine-dev", "./build/release/live_feed", seconds, tickers, slugs]
print(f"{len(pairs)} pairs, {seconds} s", flush=True)
sys.exit(subprocess.run(command, env=env).returncode)
