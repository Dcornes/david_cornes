import os
import subprocess
import sys

import pytest

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health() -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(("settings", "runs"), [
    ({}, False),
    ({"PREDICTIONS_LOCAL": "1"}, True),
    ({"PREDICTIONS_LOCAL": "1", "RENDER": "true"}, False),  # never on Render
    ({"PREDICTIONS_LOCAL": "0"}, False),
    ({"PREDICTIONS_ENABLED": "1", "PREDICTIONS_BACKGROUND": "1"}, False),  # the old settings
])
def test_the_prediction_markets_page_only_runs_locally_when_asked(settings: dict[str, str], runs: bool) -> None:
    """When it's off, its code isn't even imported, so nothing can connect to Kalshi or Polymarket."""
    code = ("import sys, app.main; "
            "print('app.predictions' in sys.modules, any('predictions' in path for path in app.main.app.openapi()['paths']))")
    env = {k: v for k, v in os.environ.items() if k != "RENDER" and not k.startswith("PREDICTIONS_")} | settings
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    assert result.stdout.split() == [str(runs), str(runs)]
