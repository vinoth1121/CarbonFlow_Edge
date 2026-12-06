"""Read-only view of the CNCIE periodic forecasting ledger."""

import json
import math

from pathlib import Path
from datetime import datetime, timezone

STATUS_FILE = (
    Path.home()
    / ".local/state/carbonflow-cncie/latest.json"
)


def timestamp(value):
    result = datetime.fromisoformat(value)

    if result.tzinfo is None:
        raise ValueError("Missing timezone")

    return result


def numeric(value, maximum=10000):
    result = float(value)

    if not math.isfinite(result):
        raise ValueError("Non-finite value")

    if not 0 <= result <= maximum:
        raise ValueError("Value outside permitted range")

    return result


def live_status(path=None, now=None):

    path = STATUS_FILE if path is None else Path(path)
    now = now or datetime.now(timezone.utc)

    result = {
        "available": False,
        "status": "UNAVAILABLE",
        "research_only": True,
        "live_forecast_qualified": False,
        "scheduler_eligible": False,
        "execution_authorized": False
    }

    try:
        with path.open("rb") as f:
            payload = f.read(1048577)

        if len(payload) > 1048576:
            raise ValueError("Status file too large")

        data = json.loads(payload)

        if data["region"] != "IN-TN":
            raise ValueError("Unexpected region")

        if data["model"] != "frozen_ridge":
            raise ValueError("Unexpected model")

        for field in (
            "live_forecast_qualified",
            "scheduler_eligible",
            "execution_authorized"
        ):
            if data[field] is not False:
                raise ValueError("Unsafe status flags")

        if data["research_only"] is not True:
            raise ValueError("Invalid research status")

        updated = timestamp(data["updated_at"])

        observed = timestamp(
            data["latest_observation"]
        )

        forecast = data["latest_forecast"]

        origin = timestamp(forecast["origin"])
        issued = timestamp(forecast["issued_at"])
        target = timestamp(forecast["target"])

        if not origin <= issued < target:
            raise ValueError("Invalid forecast chronology")

        if not observed <= updated <= now:
            raise ValueError("Invalid observation chronology")

        if issued > updated:
            raise ValueError("Invalid issuance time")

        if (target - origin).total_seconds() != 3600:
            raise ValueError("Invalid forecast horizon")

        total = data["total_forecasts"]
        scored = data["scored_forecasts"]

        if type(total) is not int or type(scored) is not int:
            raise ValueError("Invalid counts")

        if not 0 <= scored <= total or total < 1:
            raise ValueError("Invalid forecast counts")

        age = (now - observed).total_seconds() / 60

        worker_age = (now - updated).total_seconds() / 60

        model_mae = data["prospective_mae"]
        baseline_mae = data["prospective_baseline_mae"]

        if scored:
            model_mae = numeric(model_mae)
            baseline_mae = numeric(baseline_mae)

        elif model_mae is not None or baseline_mae is not None:
            raise ValueError("Metrics without scored forecasts")

        improvement = (
            100 * (baseline_mae - model_mae) / baseline_mae
            if scored and baseline_mae > 0
            else None
        )

        actual = forecast["provider_estimate"]

        if actual is not None:
            actual = numeric(actual)

        expired = now >= target

        if worker_age > 45 or age > 30:
            status = "STALE"
        elif expired:
            status = "FORECAST_EXPIRED"
        else:
            status = "EXPERIMENTAL_FORECAST"

        result.update({
            "available": True,
            "status": status,
            "region": "IN-TN",
            "unit": "gCO2/kWh",
            "model": "frozen_ridge",
            "updated_at": updated.isoformat(),
            "latest_observation": observed.isoformat(),
            "observation_age_minutes": round(age, 2),
            "worker_age_minutes": round(worker_age, 2),
            "total_forecasts": total,
            "scored_forecasts": scored,
            "prospective_mae": model_mae,
            "prospective_baseline_mae": baseline_mae,
            "prospective_improvement_percent": improvement,
            "latest_forecast": {
                "origin": origin.isoformat(),
                "issued_at": issued.isoformat(),
                "target": target.isoformat(),
                "predicted": numeric(forecast["predicted"]),
                "provider_estimate": actual,
                "expired": expired
            }
        })

    except (
        OSError, ValueError, TypeError,
        KeyError, OverflowError, AttributeError
    ):
        result["status"] = "UNAVAILABLE"

    return result
