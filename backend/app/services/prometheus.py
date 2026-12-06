
"""CarbonFlow-Edge live energy telemetry service."""

import math
import os
from datetime import datetime, timezone

import requests
from fastapi import HTTPException


PROMETHEUS_URL = os.getenv(
    "PROMETHEUS_URL",
    "http://127.0.0.1:9091",
).rstrip("/")

QUERY = (
    'kepler_node_cpu_watts'
    '{zone="package",namespace="kepler",job="kepler"}'
)

MAX_METRIC_AGE_SECONDS = 120
MAX_CLOCK_SKEW_SECONDS = 30
REQUEST_TIMEOUT_SECONDS = 5

UP = 'up{namespace="kepler",job="kepler"}'

HEALTH_FILTER = (
    f'(({UP} == 1) and '
    f'(time() - timestamp({UP}) <= '
    f'{MAX_METRIC_AGE_SECONDS}))'
)

POWER_QUERY = (
    f'{QUERY} and on(namespace,job,instance) '
    f'{HEALTH_FILTER}'
)

TIMESTAMP_QUERY = (
    f'timestamp({QUERY}) '
    f'and on(namespace,job,instance) '
    f'{HEALTH_FILTER}'
)


def query_prometheus(expression, evaluation_time):
    """Execute a bounded Prometheus instant query."""

    try:
        response = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query",
            params={
                "query": expression,
                "time": evaluation_time,
                "timeout": "4s",
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )

        response.raise_for_status()
        payload = response.json()

    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Prometheus is unavailable.",
        ) from exc

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=503,
            detail="Invalid Prometheus response.",
        )

    if payload.get("status") != "success":
        raise HTTPException(
            status_code=503,
            detail="Prometheus query failed.",
        )

    data = payload.get("data")

    if (
        not isinstance(data, dict)
        or data.get("resultType") != "vector"
        or not isinstance(data.get("result"), list)
    ):
        raise HTTPException(
            status_code=503,
            detail="Invalid Prometheus result format.",
        )

    return data["result"]


def series_identity(metric):
    """Match series independently of the metric name."""

    if not isinstance(metric, dict):
        raise ValueError("Invalid metric labels.")

    if not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in metric.items()
    ):
        raise ValueError("Invalid metric label types.")

    return tuple(
        sorted(
            (key, value)
            for key, value in metric.items()
            if key != "__name__"
        )
    )


def get_cpu_package_power():
    """Return fresh CPU package power measurements."""

    evaluation_time = datetime.now(
        timezone.utc
    ).timestamp()

    power_results = query_prometheus(
        POWER_QUERY,
        evaluation_time,
    )

    if not power_results:
        raise HTTPException(
            status_code=503,
            detail=(
                "No CPU package power measurements "
                "from healthy Kepler exporters."
            ),
        )

    timestamp_results = query_prometheus(
        TIMESTAMP_QUERY,
        evaluation_time,
    )

    sample_timestamps = {}

    for result in timestamp_results:
        try:
            identity = series_identity(result["metric"])

            _, raw_timestamp = result["value"]
            sample_timestamp = float(raw_timestamp)

            if not math.isfinite(sample_timestamp):
                continue

            sample_timestamps[identity] = sample_timestamp

        except (KeyError, TypeError, ValueError):
            continue

    measurements = []
    seen_series = set()

    now = datetime.now(timezone.utc).timestamp()

    for result in power_results:
        try:
            metric = result["metric"]
            identity = series_identity(metric)

            if identity in seen_series:
                continue

            _, raw_power = result["value"]
            power = float(raw_power)

            if not math.isfinite(power) or power < 0:
                continue

            sample_timestamp = sample_timestamps.get(
                identity
            )

            if sample_timestamp is None:
                continue

            if sample_timestamp > (
                now + MAX_CLOCK_SKEW_SECONDS
            ):
                continue

            age_seconds = max(
                0,
                now - sample_timestamp,
            )

            if age_seconds > MAX_METRIC_AGE_SECONDS:
                continue

            node_name = metric.get("node_name")

            if not node_name:
                continue

            measured_at = datetime.fromtimestamp(
                sample_timestamp,
                tz=timezone.utc,
            ).isoformat()

            measurements.append({
                "node": node_name,
                "cpu_package_power_watts": round(
                    power, 4
                ),
                "measured_at": measured_at,
                "age_seconds": round(age_seconds, 1),
                "energy_counter_path": metric.get("path"),
            })

            seen_series.add(identity)

        except (
            KeyError,
            TypeError,
            ValueError,
            OverflowError,
            OSError,
        ):
            continue

    if not measurements:
        raise HTTPException(
            status_code=503,
            detail=(
                "No recent valid CPU power "
                "measurements available."
            ),
        )

    measurements.sort(
        key=lambda item: (
            item["node"],
            item["energy_counter_path"] or "",
        )
    )

    return {
        "project": "CarbonFlow-Edge",
        "source": "Kepler / Intel RAPL",
        "metric": "kepler_node_cpu_watts",
        "energy_zone": "package",
        "unit": "W",
        "total_nodes": len({
            item["node"]
            for item in measurements
        }),
        "measurements": measurements,
    }
