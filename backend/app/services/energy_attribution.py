
"""CarbonFlow-Edge workload energy attribution."""

import math
from uuid import UUID

import requests

from .prometheus import PROMETHEUS_URL


MIN_SAMPLES = 4
MIN_COVERAGE = 0.80
MAX_SAMPLE_GAP = 30
MAX_DURATION = 3600


def calculate_pod_energy(samples, start, end):
    """Calculate observed energy without extrapolation."""

    start = float(start)
    end = float(end)

    if not all(map(math.isfinite, (start, end))):
        raise ValueError("Invalid execution timestamps.")

    duration = end - start

    if not 0 < duration <= MAX_DURATION:
        raise ValueError("Invalid execution duration.")

    points = []

    for timestamp, value in samples:
        timestamp = float(timestamp)
        value = float(value)

        if not math.isfinite(timestamp):
            raise ValueError("Invalid sample timestamp.")

        if not start <= timestamp <= end:
            continue

        if not math.isfinite(value) or value < 0:
            raise ValueError("Invalid energy counter.")

        points.append((timestamp, value))

    if len(points) < MIN_SAMPLES:
        raise ValueError("Insufficient energy samples.")

    gaps = []

    for previous, current in zip(points, points[1:]):
        gap = current[0] - previous[0]

        if gap <= 0:
            raise ValueError(
                "Duplicate or unordered timestamps."
            )

        if current[1] < previous[1]:
            raise ValueError("Energy counter reset detected.")

        gaps.append(gap)

    if max(gaps) > MAX_SAMPLE_GAP:
        raise ValueError("Excessive telemetry sample gap.")

    first_time, first_energy = points[0]
    last_time, last_energy = points[-1]

    observed_duration = last_time - first_time
    coverage = observed_duration / duration

    if coverage < MIN_COVERAGE:
        raise ValueError("Insufficient temporal coverage.")

    energy = last_energy - first_energy

    return {
        "method": "observed_counter_delta",
        "energy_zone": "package",
        "energy_scope": "attributed_cpu_package",
        "execution_duration_seconds": round(duration, 3),
        "observed_duration_seconds": round(
            observed_duration, 3
        ),
        "sample_count": len(points),
        "coverage_percent": round(coverage * 100, 2),
        "largest_sample_gap_seconds": round(max(gaps), 3),
        "unobserved_start_seconds": round(
            first_time - start, 3
        ),
        "unobserved_end_seconds": round(
            end - last_time, 3
        ),
        "first_counter_joules": first_energy,
        "last_counter_joules": last_energy,
        "observed_energy_joules": round(energy, 6),
        "observed_energy_wh": round(energy / 3600, 10),
        "observed_energy_kwh": round(
            energy / 3_600_000, 12
        ),
        "observed_average_power_watts": round(
            energy / observed_duration, 6
        ),
        "counter_resets": 0,
        "extrapolated": False,
    }


def get_pod_energy(pod_uid, started_at, finished_at):
    """Retrieve historical energy for one Kubernetes Pod."""

    pod_uid = str(UUID(pod_uid))

    if (
        started_at.utcoffset() is None
        or finished_at.utcoffset() is None
    ):
        raise ValueError("Timezone-aware timestamps required.")

    start = started_at.timestamp()
    end = finished_at.timestamp()

    duration = end - start

    if not 0 < duration <= MAX_DURATION:
        raise ValueError("Invalid execution duration.")

    window = math.ceil(duration) + 1

    selector = (
        'kepler_pod_cpu_joules_total'
        '{zone="package",'
        'namespace="kepler",'
        'job="kepler",'
        'pod_namespace="carbonflow-jobs",'
        f'pod_id="{pod_uid}"'
        '}'
    )

    query = f"{selector}[{window}s]"

    try:
        response = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query",
            params={
                "query": query,
                "time": end,
                "timeout": "8s",
            },
            timeout=10,
        )

        response.raise_for_status()
        payload = response.json()

    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(
            "Prometheus energy query unavailable."
        ) from exc

    if (
        not isinstance(payload, dict)
        or payload.get("status") != "success"
    ):
        raise RuntimeError("Prometheus energy query failed.")

    data = payload.get("data")

    if (
        not isinstance(data, dict)
        or data.get("resultType") != "matrix"
    ):
        raise ValueError("Invalid energy result format.")

    results = data.get("result")

    if not isinstance(results, list) or len(results) != 1:
        raise ValueError(
            "Missing or ambiguous Pod energy series."
        )

    series = results[0]
    metric = series["metric"]

    expected_labels = {
        "pod_id": pod_uid,
        "pod_namespace": "carbonflow-jobs",
        "namespace": "kepler",
        "job": "kepler",
        "zone": "package",
    }

    if any(
        metric.get(key) != value
        for key, value in expected_labels.items()
    ):
        raise ValueError("Pod energy identity mismatch.")

    report = calculate_pod_energy(
        series["values"],
        start,
        end,
    )

    return {
        "project": "CarbonFlow-Edge",
        "source": "Kepler / Intel RAPL",
        "pod_uid": pod_uid,
        "pod_name": metric.get("pod_name"),
        "namespace": metric["pod_namespace"],
        "node": metric.get("node_name"),
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        **report,
    }
