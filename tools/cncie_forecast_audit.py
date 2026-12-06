"""Read-only CNCIE prospective forecast audit."""

import json
import hashlib
import math
import sys

from pathlib import Path
from datetime import datetime, timezone
from urllib.request import urlopen

source = Path(sys.argv[1])
out = Path(sys.argv[2])

out.mkdir(parents=True, exist_ok=True)

report = json.loads(
    (source / "FORECAST-REPORT.json").read_text()
)

forecast = report["experimental_forecast"]

assert report["region"] == "IN-TN"
assert forecast is not None
assert forecast["experimental"] is True

target = datetime.fromisoformat(
    forecast["target_time"]
)

issued = datetime.fromisoformat(
    forecast["issued_at"]
)

assert issued < target

now = datetime.now(timezone.utc)

audit = {
    "region": "IN-TN",
    "forecast": forecast,
    "checked_at": now.isoformat(),
    "status": "PENDING",
    "scheduler_eligible": False,
    "production_ready": False,
    "execution_authorized": False
}

if now >= target:

    url = (
        "https://india-energy-data.vercel.app"
        "/api/v1/zone/IN-TN/history"
        "?metric=carbon_intensity&hours=168"
    )

    try:
        with urlopen(url, timeout=30) as response:
            payload = response.read(10485761)

        assert len(payload) <= 10485760

        (out / "observed-source.json").write_bytes(
            payload
        )

        data = json.loads(payload)

        assert data["zone"] == "IN-TN"
        assert data["metric"] == "carbon_intensity"

        observations = {}

        for row in data["points"]:

            stamp = datetime.fromisoformat(row["ts"])
            value = float(row["value"])

            assert stamp.tzinfo is not None
            assert row["unit"] == "gCO2/kWh"
            assert math.isfinite(value)
            assert 0 <= value <= 10000

            if stamp in observations:
                assert observations[stamp] == value

            observations[stamp] = value

        eligible = [
            t for t in observations if t <= target
        ]

        if eligible and max(observations) >= target:

            stamp = max(eligible)

            if (target - stamp).total_seconds() <= 1200:

                actual = observations[stamp]

                predicted = forecast[
                    "estimated_intensity_gco2_kwh"
                ]

                audit.update({
                    "status": "SCORED",
                    "observation_time": stamp.isoformat(),
                    "provider_observed_estimate": actual,
                    "absolute_error": abs(
                        predicted - actual
                    ),
                    "signed_error": predicted - actual,
                    "unit": "gCO2/kWh",
                    "source_sha256": hashlib.sha256(
                        payload
                    ).hexdigest()
                })

    except Exception as error:
        audit["status"] = "REVIEW"
        audit["error"] = str(error)

else:
    audit["reason"] = "Forecast target not reached"

path = out / "PROSPECTIVE-AUDIT.json"

path.write_text(json.dumps(audit, indent=2))

print(json.dumps(audit, indent=2))
print("CNCIE_FORECAST_AUDIT_COMPLETED")
