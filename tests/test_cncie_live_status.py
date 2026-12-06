import io
import json
import runpy
import sqlite3
import sys

from pathlib import Path
from datetime import datetime, timezone, timedelta

import pytest

from backend.app.services.cncie_live_status import (
    live_status,
)


@pytest.fixture
def snapshot(tmp_path):
    now = datetime.now(timezone.utc)

    data = {
        "region": "IN-TN",
        "model": "frozen_ridge",
        "updated_at": now.isoformat(),
        "latest_observation": now.isoformat(),
        "total_forecasts": 2,
        "scored_forecasts": 0,
        "prospective_mae": None,
        "prospective_baseline_mae": None,
        "research_only": True,
        "live_forecast_qualified": False,
        "scheduler_eligible": False,
        "execution_authorized": False,
        "latest_forecast": {
            "origin": (now - timedelta(minutes=15)).isoformat(),
            "issued_at": now.isoformat(),
            "target": (now + timedelta(minutes=45)).isoformat(),
            "predicted": 718.03,
            "provider_estimate": None
        }
    }

    path = tmp_path / "latest.json"
    path.write_text(json.dumps(data))

    return path, data, now


def test_fresh_live_status(snapshot):
    path, data, now = snapshot
    result = live_status(path, now)

    assert result["available"] is True
    assert result["status"] == "EXPERIMENTAL_FORECAST"
    assert result["latest_forecast"]["predicted"] == 718.03
    assert result["execution_authorized"] is False


def test_stale_live_status(snapshot):
    path, data, now = snapshot

    result = live_status(
        path, now + timedelta(minutes=50)
    )

    assert result["status"] == "STALE"
    assert result["latest_forecast"]["expired"] is True


def test_missing_status(tmp_path):
    result = live_status(tmp_path / "missing.json")

    assert result["available"] is False
    assert result["scheduler_eligible"] is False


def test_unsafe_flags_rejected(snapshot):
    path, data, now = snapshot
    data["execution_authorized"] = True

    path.write_text(json.dumps(data))

    result = live_status(path, now)

    assert result["available"] is False
    assert result["execution_authorized"] is False


def test_scored_metrics(snapshot):
    path, data, now = snapshot

    data["scored_forecasts"] = 1
    data["prospective_mae"] = 10
    data["prospective_baseline_mae"] = 20

    path.write_text(json.dumps(data))

    result = live_status(path, now)

    assert result["prospective_improvement_percent"] == 50


def test_worker_offline_idempotency(tmp_path, monkeypatch):

    # Synthetic provider response. No network calls.
    now = datetime.now(timezone.utc).timestamp()
    origin = int(now // 900 * 900) - 900

    def iso(t):
        return datetime.fromtimestamp(
            t, timezone.utc
        ).isoformat()

    old = origin - 7200

    model = {
        "intercept": 500.0,
        "mean": [0.0] * 9,
        "scale": [1.0] * 9,
        "coefficients": [0.0] * 9,
        "training_source_sha256": "a" * 64,
        "original_persistence": 500.0,
        "original_forecast": {
            "data_origin": iso(old),
            "issued_at": iso(old + 60),
            "target_time": iso(old + 3600),
            "estimated_intensity_gco2_kwh": 500.0
        }
    }

    (tmp_path / "model.json").write_text(
        json.dumps(model)
    )

    payload = json.dumps({
        "zone": "IN-TN",
        "metric": "carbon_intensity",
        "points": [
            {
                "ts": iso(origin - i * 900),
                "value": 500.0,
                "unit": "gCO2/kWh"
            }
            for i in range(110)
        ]
    }).encode()

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *args, **kwargs: io.BytesIO(payload)
    )

    worker = Path("tools/cncie_live_worker.py").resolve()

    monkeypatch.setattr(
        sys, "argv", [str(worker), str(tmp_path)]
    )

    runpy.run_path(str(worker), run_name="__main__")
    runpy.run_path(str(worker), run_name="__main__")

    result = json.loads(
        (tmp_path / "latest.json").read_text()
    )

    assert result["total_forecasts"] == 2
    assert result["scored_forecasts"] == 1
    assert result["prospective_mae"] == 0
    assert result["execution_authorized"] is False

    with sqlite3.connect(
        tmp_path / "forecast-ledger.sqlite3"
    ) as db:
        count = db.execute(
            "SELECT COUNT(*) FROM forecasts"
        ).fetchone()[0]

        assert count == 2
