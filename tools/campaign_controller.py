"""Scientific validation and sequencing for CarbonFlow campaigns."""

import argparse
import hashlib
import json
import math
import re

from decimal import Decimal
from pathlib import Path


ROOT = Path("evidence/campaign-v1")

PLAN_HASH = (
    "6cbd10039d1f6cd6064c57c9a2c89923b"
    "340cd4c517c25d4461c72c69d93431c"
)

BASELINE_HASH = (
    "3d1ee6995935ea899c304c756c0c99535"
    "c8c350eca778fbe8bf08adde6d7b5f3"
)

FEATURES = {
    "node_cpu_frequency",
    "node_cpu_seconds",
    "node_load1",
    "node_available_memory",
}

REQUIRED_EVIDENCE = {
    "preflight.json",
    "pre-registration-telemetry.json",
    "execution-evidence.json",
    "execution-telemetry.json",
    "computation.json",
    "benchmark.log",
    "kubernetes-job.json",
    "kubernetes-pod.json",
    "prometheus-raw-energy.json",
    "raw-energy-recalculation.json",
    "energy-measurement.json",
    "pilot-quality.json",
    "database-after.json",
    "runtime-after.json",
    "qualification.json",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    require(
        path.is_file() and not path.is_symlink(),
        f"Invalid evidence file: {path}",
    )

    return json.loads(path.read_text())


def verify_manifest(directory):

    require(
        directory.is_dir() and not directory.is_symlink(),
        "Invalid evidence directory",
    )

    manifest = directory / "SHA256SUMS"

    require(
        manifest.is_file() and not manifest.is_symlink(),
        "Missing checksum manifest",
    )

    seen = set()

    for line in manifest.read_text().splitlines():

        match = re.fullmatch(
            r"([0-9a-f]{64})  ([A-Za-z0-9_.-]+)",
            line,
        )

        require(match is not None, "Invalid manifest entry")

        expected, name = match.groups()

        require(
            name not in {".", "..", "SHA256SUMS"},
            "Invalid filename",
        )

        require(name not in seen, "Duplicate manifest entry")

        path = directory / name

        require(
            path.is_file() and not path.is_symlink(),
            f"Missing evidence: {name}",
        )

        require(
            digest(path) == expected,
            f"Checksum mismatch: {name}",
        )

        seen.add(name)

    actual = {
        path.name
        for path in directory.iterdir()
        if path.name != "SHA256SUMS"
    }

    require(seen == actual, "Manifest inventory mismatch")

    require(
        REQUIRED_EVIDENCE <= seen,
        "Incomplete experiment evidence",
    )

    return seen


def validate_energy(result):

    observed = Decimal(str(
        result["observed_duration_seconds"]
    ))

    duration = Decimal(str(
        result["execution_duration_seconds"]
    ))

    gap = Decimal(str(
        result["largest_sample_gap_seconds"]
    ))

    energy = Decimal(str(
        result["observed_energy_joules"]
    ))

    power = Decimal(str(
        result["observed_average_power_watts"]
    ))

    require(
        all(value.is_finite() for value in (
            observed, duration, gap, energy, power
        )),
        "Non-finite energy statistics",
    )

    require(
        0 < observed <= duration,
        "Invalid observed duration",
    )

    require(
        120 <= duration <= 122,
        "Invalid execution duration",
    )

    require(
        observed * 100 >= duration * 95,
        "Energy coverage below 95 percent",
    )

    require(
        0 < gap <= 3,
        "Energy sample gap exceeds policy",
    )

    require(energy > 0, "Non-positive energy")

    require(power > 0, "Non-positive power")

    require(
        type(result["sample_count"]) is int
        and result["sample_count"] >= 4,
        "Insufficient energy samples",
    )

    require(
        result["counter_resets"] == 0,
        "Energy counter reset detected",
    )

    require(
        result["extrapolated"] is False,
        "Extrapolated energy is prohibited",
    )

    require(
        result["energy_scope"] == "attributed_cpu_package",
        "Incorrect energy measurement scope",
    )

    return True


def validate_features(archive):

    require(
        set(archive) == FEATURES,
        "Unexpected predictive features",
    )

    summary = {}

    for name, item in archive.items():

        start = float(item["window_start"])
        end = float(item["window_end"])

        require(
            math.isfinite(start)
            and math.isfinite(end)
            and end - start == 180,
            "Invalid feature window",
        )

        response = item["prometheus_response"]

        require(
            response["status"] == "success",
            "Prometheus query failed",
        )

        require(
            response["data"]["resultType"] == "matrix",
            "Invalid Prometheus result type",
        )

        series = response["data"]["result"]

        require(bool(series), f"No series: {name}")

        counts = []

        for metric in series:

            points = []

            for timestamp, value in metric["values"]:

                timestamp = float(timestamp)
                value = float(value)

                require(
                    math.isfinite(timestamp)
                    and math.isfinite(value),
                    f"Invalid sample: {name}",
                )

                if start <= timestamp <= end:
                    points.append((timestamp, value))

            require(
                len(points) >= 3,
                f"Insufficient samples: {name}",
            )

            require(
                all(
                    b[0] > a[0]
                    for a, b in zip(points, points[1:])
                ),
                f"Unordered or duplicate samples: {name}",
            )

            counts.append(len(points))

        summary[name] = {
            "series_count": len(counts),
            "minimum_samples": min(counts),
        }

    return summary


def validate_completed(directory, slot):

    verify_manifest(directory)

    quality = load(directory / "pilot-quality.json")

    require(
        quality["experiment_id"] == slot["experiment_id"],
        "Experiment identity mismatch",
    )

    require(
        quality["experiment_kind"] == "campaign",
        "Not a campaign experiment",
    )

    require(
        quality["execution_profile"] == slot["execution_profile"],
        "CPU profile mismatch",
    )

    require(
        quality["pilot_accepted"] is True,
        "Previous experiment rejected",
    )

    checks = quality["checks"]

    require(
        isinstance(checks, dict)
        and bool(checks)
        and all(value is True for value in checks.values()),
        "Scientific quality checks failed",
    )

    preflight = load(directory / "preflight.json")

    require(
        preflight["plan_sha256"] == PLAN_HASH,
        "Experiment plan mismatch",
    )

    validate_energy(
        load(directory / "raw-energy-recalculation.json")
    )

    validate_features(
        load(directory / "pre-registration-telemetry.json")
    )

    return quality


def next_experiment(plan, runs_root):

    experiments = plan["experiments"]

    require(len(experiments) == 15, "Invalid campaign size")

    expected = {
        f"C{number:02d}"
        for number in range(1, 16)
    }

    require(
        {slot["experiment_id"] for slot in experiments}
        == expected,
        "Invalid experiment identities",
    )

    require(
        [slot["experiment_id"] for slot in experiments]
        == sorted(expected),
        "Invalid experiment order",
    )

    if runs_root.exists():

        require(
            runs_root.is_dir()
            and not runs_root.is_symlink(),
            "Invalid campaign runs directory",
        )

        existing = {
            path.name for path in runs_root.iterdir()
        }

    else:
        existing = set()

    require(
        existing <= expected,
        "Unexpected campaign run directory",
    )

    identities = {
        "workload_id": set(),
        "run_id": set(),
        "measurement_id": set(),
    }

    for index, slot in enumerate(experiments):

        name = slot["experiment_id"]

        if name not in existing:

            require(
                not any(
                    later["experiment_id"] in existing
                    for later in experiments[index + 1:]
                ),
                "Experiment sequence violation",
            )

            return slot

        quality = validate_completed(
            runs_root / name,
            slot,
        )

        for key, used in identities.items():

            value = quality[key]

            require(
                isinstance(value, str) and bool(value),
                f"Invalid identity: {key}",
            )

            require(
                value not in used,
                f"Duplicate identity: {key}",
            )

            used.add(value)

    return None


def inspect_campaign(root):

    plan_path = root / "plan.json"
    baseline_path = root / "runtime-baseline.json"

    plan = load(plan_path)
    baseline = load(baseline_path)

    require(
        digest(plan_path) == PLAN_HASH,
        "Campaign plan checksum mismatch",
    )

    require(
        digest(baseline_path) == BASELINE_HASH,
        "Runtime baseline checksum mismatch",
    )

    require(
        baseline["plan_sha256"] == PLAN_HASH,
        "Baseline plan mismatch",
    )

    require(
        baseline["runtime_baseline_validated"] is True,
        "Unverified runtime baseline",
    )

    require(
        plan["safety"]["execution_authorized"] is False,
        "Unexpected execution authorization",
    )

    require(
        plan["dataset_policy"]["training_authorized"] is False,
        "Unexpected training authorization",
    )

    return next_experiment(plan, root / "runs")


def main():

    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--inspect",
        action="store_true",
        required=True,
    )

    parser.parse_args()

    slot = inspect_campaign(ROOT)

    if slot is None:

        print("All campaign experiments completed")

    else:

        print("Next experiment:", slot["experiment_id"])
        print("CPU profile:", slot["execution_profile"])
        print("CPU limit:", slot["cpu_limit_millicores"])
        print("Duration:", slot["planned_duration_seconds"])
        print("Partition:", slot["dataset_partition"])

    print("Execution authorized: False")
    print("Training authorized: False")
    print("Workloads submitted: 0")
    print("CAMPAIGN CONTROLLER INSPECTION PASSED")


if __name__ == "__main__":
    main()
