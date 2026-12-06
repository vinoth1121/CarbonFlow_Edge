"""CNCIE periodic research-only forecasting worker."""

import bisect
import hashlib
import json
import math
import sqlite3
import sys

from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

STATE = Path(sys.argv[1])

MODEL = json.loads(
    (STATE / "model.json").read_text()
)

URL = (
    "https://india-energy-data.vercel.app"
    "/api/v1/zone/IN-TN/history"
    "?metric=carbon_intensity&hours=168"
)

STEP = 900
HORIZON = 3600

def iso(t):
    return datetime.fromtimestamp(
        t, timezone.utc
    ).isoformat()

def timestamp(value):
    dt = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )
    if dt.tzinfo is None:
        raise ValueError("Timezone missing")
    return dt.timestamp()

def fetch():
    request = Request(
        URL,
        headers={
            "User-Agent": "CarbonFlow-Edge-CNCIE/1.0",
            "Accept": "application/json"
        }
    )

    with urlopen(request, timeout=45) as response:
        payload = response.read(10485761)

    if len(payload) > 10485760:
        raise ValueError("Response too large")

    return payload

def main():
    payload = fetch()

    now = datetime.now(timezone.utc).timestamp()

    digest = hashlib.sha256(payload).hexdigest()

    data = json.loads(payload)

    assert data["zone"] == "IN-TN"
    assert data["metric"] == "carbon_intensity"

    observations = {}

    for row in data["points"]:

        t = timestamp(row["ts"])
        value = float(row["value"])

        if row["unit"] != "gCO2/kWh":
            raise ValueError("Unexpected unit")

        if not math.isfinite(value) or not 0 <= value <= 10000:
            raise ValueError("Invalid observation")

        if t > now:
            continue

        if t in observations and observations[t] != value:
            raise ValueError("Conflicting duplicate observation")

        observations[t] = value

    times = sorted(observations)

    if not times:
        raise ValueError("No usable observations")

    snapshots = STATE / "snapshots"
    snapshots.mkdir(exist_ok=True)

    path = snapshots / (digest + ".json")

    if not path.exists():
        with path.open("xb") as f:
            f.write(payload)

    def asof(t):
        i = bisect.bisect_right(times, t) - 1

        if i < 0 or t - times[i] > 1200:
            return None

        stamp = times[i]
        return stamp, observations[stamp]

    def features(t):
        lags = [
            asof(t - n * STEP)
            for n in (0, 1, 2, 4, 8, 96)
        ]

        seasonal = asof(t + HORIZON - 86400)

        if seasonal is None or any(v is None for v in lags):
            return None

        values = [v[1] for v in lags]

        phase = 2 * math.pi * (t % 86400) / 86400

        return (
            values + [
                seasonal[1],
                math.sin(phase),
                math.cos(phase)
            ],
            values[0]
        )

    def predict(values):
        assert len(values) == 9

        result = MODEL["intercept"]

        for x, mean, scale, coef in zip(
            values,
            MODEL["mean"],
            MODEL["scale"],
            MODEL["coefficients"],
            strict=True
        ):
            assert scale > 0

            result += ((x - mean) / scale) * coef

        assert math.isfinite(result)

        return max(0.0, min(10000.0, result))

    db = sqlite3.connect(
        STATE / "forecast-ledger.sqlite3",
        timeout=10
    )

    with db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS forecasts (
                origin INTEGER PRIMARY KEY,
                issued REAL NOT NULL,
                target INTEGER NOT NULL,
                predicted REAL NOT NULL,
                persistence REAL NOT NULL,
                source_hash TEXT NOT NULL,
                actual REAL,
                observed_at REAL,
                scored_at REAL,
                observation_hash TEXT
            )
        """)

        original = MODEL["original_forecast"]

        db.execute("""
            INSERT OR IGNORE INTO forecasts (
                origin, issued, target, predicted,
                persistence, source_hash
            ) VALUES (?, ?, ?, ?, ?, ?)
        """, (
            int(timestamp(original["data_origin"])),
            timestamp(original["issued_at"]),
            int(timestamp(original["target_time"])),
            original["estimated_intensity_gco2_kwh"],
            MODEL["original_persistence"],
            MODEL["training_source_sha256"]
        ))

        scored = 0

        pending = db.execute("""
            SELECT origin, target
            FROM forecasts
            WHERE actual IS NULL AND target <= ?
        """, (now,)).fetchall()

        for origin, target in pending:
            if times[-1] < target:
                continue

            actual = asof(target)

            if actual is None:
                continue

            stamp, value = actual

            db.execute("""
                UPDATE forecasts
                SET actual = ?,
                    observed_at = ?,
                    scored_at = ?,
                    observation_hash = ?
                WHERE origin = ?
                  AND actual IS NULL
            """, (
                value, stamp, now, digest, origin
            ))

            scored += 1

        age = (now - times[-1]) / 60
        origin = int(times[-1] // STEP * STEP)
        target = origin + HORIZON

        f = features(origin)

        state = "NO_FRESH_FORECAST"

        if 0 <= age <= 30 and f is not None and target > now:

            values, persistence = f
            predicted = predict(values)

            cursor = db.execute("""
                INSERT OR IGNORE INTO forecasts (
                    origin, issued, target, predicted,
                    persistence, source_hash
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (
                origin, now, target, predicted,
                persistence, digest
            ))

            state = (
                "FORECAST_ISSUED"
                if cursor.rowcount == 1
                else "EXISTING_FORECAST_PRESERVED"
            )

        total, verified = db.execute("""
            SELECT COUNT(*), COUNT(actual)
            FROM forecasts
        """).fetchone()

        model_mae, baseline_mae = db.execute("""
            SELECT AVG(ABS(predicted - actual)),
                   AVG(ABS(persistence - actual))
            FROM forecasts
            WHERE actual IS NOT NULL
        """).fetchone()

        latest = db.execute("""
            SELECT origin, issued, target, predicted, actual
            FROM forecasts
            ORDER BY origin DESC
            LIMIT 1
        """).fetchone()

    db.close()

    report = {
        "engine": "CNCIE",
        "region": "IN-TN",
        "model": "frozen_ridge",
        "updated_at": iso(now),
        "latest_observation": iso(times[-1]),
        "observation_age_minutes": round(age, 2),
        "source_sha256": digest,
        "worker_state": state,
        "total_forecasts": total,
        "scored_forecasts": verified,
        "newly_scored": scored,
        "prospective_mae": model_mae,
        "prospective_baseline_mae": baseline_mae,
        "latest_forecast": {
            "origin": iso(latest[0]),
            "issued_at": iso(latest[1]),
            "target": iso(latest[2]),
            "predicted": latest[3],
            "provider_estimate": latest[4],
            "expired": latest[2] <= now
        },
        "research_only": True,
        "original_publication_times_verified": False,
        "live_forecast_qualified": False,
        "scheduler_eligible": False,
        "execution_authorized": False
    }

    temporary = STATE / "latest.tmp"

    temporary.write_text(
        json.dumps(report, indent=2)
    )

    temporary.replace(STATE / "latest.json")

    print(json.dumps(report, indent=2))

if __name__ == "__main__":
    main()
