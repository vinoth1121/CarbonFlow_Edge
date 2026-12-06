"""Read operator-provided regional carbon signals from atomic JSON snapshots."""
import json
import logging
import os
import sqlite3
from pathlib import Path

from .carbon_forecast import CarbonIntensityForecast
from .carbon_intensity import CarbonIntensitySignal

log = logging.getLogger(__name__)


def read_feed(region, variable, contract):
    directory = os.getenv(variable)
    if not directory:
        return ()
    # The router validates region before reaching this filesystem boundary.
    if not region.isascii() or not all(c.isupper() or c.isdigit() or c == "-" for c in region):
        return ()
    try:
        with (Path(directory) / f"{region}.json").open("rb") as stream:
            raw = stream.read(262145)
        if len(raw) > 262144:
            raise ValueError("Feed exceeds size limit")
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError("Expected an array")
        signals = []
        for row in rows:
            # Provider metadata must be explicit, including accounting assumptions.
            if not {"unit", "accounting_basis", "emission_factor_type", "intensity_type",
                    "temporal_granularity"}.issubset(row):
                raise ValueError("Missing accounting metadata")
            signal = contract(**row)
            if signal.region != region:
                raise ValueError("Region mismatch")
            signals.append(signal)
        return tuple(signals)
    except (OSError, TypeError, ValueError, UnicodeError):
        log.warning("Regional carbon feed unavailable for %s in %s", region, variable)
        return ()


def regional_inputs(region):
    if os.getenv("CARBONFLOW_CARBON_MODE") == "native":
        from .native_carbon import scheduler_inputs
        try:
            return scheduler_inputs(region)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            log.warning("Native carbon input unavailable for %s", region)
            return None, ()
    actual = read_feed(region, "CARBONFLOW_ACTUAL_FEED", CarbonIntensitySignal)
    forecasts = read_feed(region, "CARBONFLOW_FORECAST_FEED", CarbonIntensityForecast)
    return max(actual, key=lambda s: (s.data_timestamp, s.fetched_at), default=None), forecasts
