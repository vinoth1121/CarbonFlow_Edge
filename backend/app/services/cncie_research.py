"""Read-only CNCIE experimental forecast evidence."""

import json
import math

from pathlib import Path
from datetime import datetime, timezone


def research_status(report_path: Path) -> dict:

    report = json.loads(
        report_path.read_text(encoding="utf-8")
    )

    if report["region"] != "IN-TN":
        raise ValueError("Unexpected carbon region")

    if report["unit"] != "gCO2/kWh":
        raise ValueError("Unexpected measurement unit")

    selected = report["selected_model"]

    models = report["held_out_results"]

    baseline = float(models["persistence"]["mae"])
    model_mae = float(models[selected]["mae"])

    if not all(
        math.isfinite(v) and v >= 0
        for v in (baseline, model_mae)
    ):
        raise ValueError("Invalid forecast metrics")

    improvement = (
        100 * (baseline - model_mae) / baseline
        if baseline > 0 else None
    )

    forecast = report.get("experimental_forecast")

    state = "UNAVAILABLE"

    if forecast is not None:

        target = datetime.fromisoformat(
            forecast["target_time"]
        )

        issued = datetime.fromisoformat(
            forecast["issued_at"]
        )

        if (
            target.tzinfo is None
            or issued.tzinfo is None
            or issued >= target
        ):
            raise ValueError("Invalid forecast timestamps")

        value = float(
            forecast["estimated_intensity_gco2_kwh"]
        )

        if not math.isfinite(value) or not 0 <= value <= 10000:
            raise ValueError("Invalid forecast value")

        now = datetime.now(timezone.utc)

        state = (
            "AWAITING_OBSERVATION"
            if now >= target
            else "EXPERIMENTAL_FORECAST"
        )

    return {
        "engine": "CNCIE",
        "region": "IN-TN",
        "unit": "gCO2/kWh",
        "selected_model": selected,
        "forecast_horizon_minutes": 60,
        "held_out_mae": model_mae,
        "baseline_mae": baseline,
        "mae_improvement_percent": improvement,
        "held_out_samples": models[selected]["samples"],
        "forecast_state": state,
        "experimental_forecast": forecast,
        "research_only": True,
        "live_forecast_qualified": False,
        "scheduler_eligible": False,
        "execution_authorized": False
    }
