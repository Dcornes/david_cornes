"""Run an engine tool in the trading-engine-dev container with the exchange keys from backend/.env in
its environment (passed by name: their values never appear on a command line or in output).
Usage: python run_with_keys.py <tool> [args...]   e.g. run_with_keys.py rest_check"""
import os
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

repo = Path(__file__).resolve().parents[2]
names = ["KALSHI_PUBLIC_KEY", "KALSHI_PRIVATE_KEY", "KALSHI_API_KEY_ID", "POLYMARKET_PUBLIC_KEY", "POLYMARKET_PRIVATE_KEY",
         "POLYMARKET_US_KEY_ID", "POLYMARKET_US_SECRET_KEY"]
values = {k: v for k, v in dotenv_values(repo / "backend" / ".env").items() if k in names and v}
command = ["docker", "run", "--rm", *[a for k in values for a in ("-e", k)], "-v", f"{repo}:/repo", "-w", "/repo/engine",
           "trading-engine-dev", f"./build/release/{sys.argv[1]}", *sys.argv[2:]]
sys.exit(subprocess.run(command, env={**os.environ, **values, "MSYS_NO_PATHCONV": "1"}).returncode)
