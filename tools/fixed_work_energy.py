"""Strict energy collection for fixed-work research."""

import math

from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from datetime import datetime
from pathlib import Path

from tools import campaign_controller as cc

from backend.app.services.energy_attribution import (
    calculate_pod_energy,
)


METRIC = "kepler_pod_cpu_joules_total"

ENERGY_SCOPE = "attributed_cpu_package"

MINIMUM_COVERAGE = 95

MAXIMUM_GAP_SECONDS = 3

NAMESPACE = "carbonflow-jobs"


def require(condition, message):

    if not condition:
        raise ValueError(message)


def timestamp(value):

    parsed = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    require(
        parsed.utcoffset() is not None,
        "Timezone-aware execution timestamp required",
    )

    return parsed.timestamp()


def number(value):

    result = float(value)

    require(
        math.isfinite(result),
        "Nonfinite energy observation",
    )

    return result


def validate_series(raw, identity, start, end):

    require(
        math.isfinite(start)
        and math.isfinite(end)
        and end > start,
        "Invalid execution window",
    )

    require(
        raw["status"] == "success",
        "Prometheus query unsuccessful",
    )

    require(
        raw["data"]["resultType"] == "matrix",
        "Expected Prometheus range-vector response",
    )

    series = raw["data"]["result"]

    require(
        len(series) == 1,
        "Expected exactly one energy series",
    )

    item = series[0]

    labels = item["metric"]

    expected = {
        "__name__": METRIC,
        "zone": "package",
        "namespace": "kepler",
        "job": "kepler",
        "pod_namespace": NAMESPACE,
        "pod_id": identity["pod_uid"],
        "pod_name": identity["pod_name"],
        "node_name": identity["node"],
    }

    for key, value in expected.items():

        require(
            labels.get(key) == value,
            f"Energy identity mismatch: {key}",
        )

    samples = item["values"]

    require(
        len(samples) >= 4,
        "Insufficient energy observations",
    )

    points = []

    for sample in samples:

        require(
            len(sample) == 2,
            "Malformed energy sample",
        )

        t = number(sample[0])
        v = number(sample[1])

        require(v >= 0, "Negative energy counter")

        if points:

            require(
                t > points[-1][0],
                "Duplicate or unordered timestamps",
            )

        points.append((t, v))

    observed = [
        (t, v)
        for t, v in points
        if start <= t <= end
    ]

    require(
        len(observed) >= 4,
        "Insufficient in-window energy samples",
    )

    require(
        all(
            current[1] >= previous[1]
            for previous, current in zip(
                observed, observed[1:]
            )
        ),
        "Energy counter reset detected",
    )

    duration = end - start

    observed_duration = (
        observed[-1][0] - observed[0][0]
    )

    coverage = (
        100 * observed_duration / duration
    )

    largest_gap = max(
        current[0] - previous[0]
        for previous, current in zip(
            observed, observed[1:]
        )
    )

    require(
        coverage >= MINIMUM_COVERAGE,
        "Energy coverage below 95 percent",
    )

    require(
        largest_gap <= MAXIMUM_GAP_SECONDS,
        "Energy observation gap exceeds 3 seconds",
    )

    require(
        observed[-1][1] > observed[0][1],
        "Nonpositive observed energy",
    )

    return samples, {
        "sample_count": len(observed),
        "observed_duration_seconds": observed_duration,
        "unrounded_coverage_percent": coverage,
        "largest_sample_gap_seconds": largest_gap,
        "counter_resets": 0,
    }


def normalize_result(result):

    if is_dataclass(result):

        return asdict(result)

    if isinstance(result, Mapping):

        return dict(result)

    if hasattr(result, "model_dump"):

        return result.model_dump()

    if hasattr(result, "_asdict"):

        return result._asdict()

    raise TypeError(
        "Unsupported energy calculator result type: "
        + type(result).__name__
    )


def calculate_verified_energy(raw, identity):

    start = timestamp(identity["started_at"])
    end = timestamp(identity["finished_at"])

    samples, checks = validate_series(
        raw,
        identity,
        start,
        end,
    )

    result = normalize_result(
        calculate_pod_energy(
            samples,
            start,
            end,
        )
    )

    required_fields = (
        "observed_energy_joules",
        "observed_average_power_watts",
        "observed_duration_seconds",
        "coverage_percent",
        "largest_sample_gap_seconds",
        "sample_count",
    )

    require(
        all(field in result for field in required_fields),
        "Unexpected calculator schema: "
        + str(sorted(result)),
    )

    for field in required_fields:

        require(
            number(result[field]) > 0,
            f"Invalid calculator result: {field}",
        )

    for field in (
        "sample_count",
        "observed_duration_seconds",
        "largest_sample_gap_seconds",
    ):

        require(
            math.isclose(
                number(result[field]),
                checks[field],
                rel_tol=0,
                abs_tol=0.000001,
            ),
            f"Independent validation failed: {field}",
        )

    require(
        abs(
            number(result["coverage_percent"])
            - checks["unrounded_coverage_percent"]
        ) <= 0.005001,
        "Calculator coverage mismatch",
    )

    require(
        result.get("extrapolated") is False,
        "Extrapolated energy is not accepted",
    )

    require(
        result.get("counter_resets") == 0,
        "Calculator reported counter reset",
    )

    require(
        result.get("energy_scope") == ENERGY_SCOPE,
        "Unexpected calculator energy scope",
    )

    return {
        **result,
        "independent_quality_checks": checks,
        "pod_uid": identity["pod_uid"],
        "measurement_accepted": True,
    }


def replay_archive(directory):

    identity = cc.load(
        directory / "execution-evidence.json"
    )

    raw = cc.load(
        directory / "prometheus-raw-energy.json"
    )

    reference = cc.load(
        directory / "raw-energy-recalculation.json"
    )

    result = calculate_verified_energy(
        raw,
        identity,
    )

    for field in (
        "observed_energy_joules",
        "observed_average_power_watts",
        "observed_duration_seconds",
        "coverage_percent",
        "largest_sample_gap_seconds",
        "sample_count",
    ):

        require(
            Decimal(str(result[field]))
            == Decimal(str(reference[field])),
            f"Archived measurement mismatch: {field}",
        )

    print(
        directory.name,
        "| Energy:", result["observed_energy_joules"],
        "J | Coverage:", result["coverage_percent"],
        "% | Samples:", result["sample_count"],
        "| EXACT REPLAY VERIFIED",
    )

    return result


def main():

    root = Path("evidence/campaign-v1")

    require(
        cc.inspect_campaign(root) is None,
        "Original campaign incomplete",
    )

    for experiment in ("C01", "C03"):

        replay_archive(
            root / "runs" / experiment
        )

    print("Original evidence modified: False")
    print("New workloads submitted: 0")
    print("FIXED-WORK ENERGY REPLAY PASSED")


if __name__ == "__main__":
    main()
