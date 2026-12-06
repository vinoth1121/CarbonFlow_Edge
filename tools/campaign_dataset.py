"""Construct leakage-controlled CarbonFlow campaign datasets."""

import csv
import hashlib
import json
import math
import tempfile

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from statistics import mean

from tools import campaign_controller as cc


ROOT = Path("evidence/campaign-v1")

FEATURE_COLUMNS = [
    "cpu_limit_millicores",
    "cpu_request_millicores",
    "memory_limit_mib",
    "planned_duration_seconds",
    "mean_cpu_frequency_mhz",
    "non_idle_cpu_percent",
    "mean_system_load",
    "mean_available_memory_mib",
]

IDENTITY_COLUMNS = [
    "experiment_id",
    "block",
    "execution_profile",
    "workload_id",
    "run_id",
    "measurement_id",
]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_timestamp(value):

    timestamp = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    return timestamp.timestamp()


def extract_features(archive):

    cc.validate_features(archive)

    windows = {
        (
            float(item["window_start"]),
            float(item["window_end"]),
        )
        for item in archive.values()
    }

    require(
        len(windows) == 1,
        "Feature windows differ",
    )

    start, end = windows.pop()

    def get_series(name):

        result = archive[name][
            "prometheus_response"
        ]["data"]["result"]

        output = []

        for series in result:

            points = [
                (float(t), float(v))
                for t, v in series["values"]
                if start <= float(t) <= end
            ]

            require(
                len(points) >= 3,
                f"Insufficient observations: {name}",
            )

            require(
                all(
                    math.isfinite(t)
                    and math.isfinite(v)
                    and v >= 0
                    for t, v in points
                ),
                f"Invalid observations: {name}",
            )

            require(
                end - points[-1][0] <= 45,
                f"Stale telemetry: {name}",
            )

            require(
                points[-1][0] - points[0][0] >= 120,
                f"Insufficient observation span: {name}",
            )

            output.append(
                (series["metric"], points)
            )

        return output

    frequency = get_series("node_cpu_frequency")

    counters = get_series("node_cpu_seconds")

    load = get_series("node_load1")

    memory = get_series("node_available_memory")

    require(
        len(load) == 1 and len(memory) == 1,
        "Unexpected node count",
    )

    instances = {
        labels.get("instance")
        for group in (frequency, counters, load, memory)
        for labels, points in group
    }

    require(
        len(instances) == 1 and None not in instances,
        "Mixed node telemetry",
    )

    frequencies = [
        value
        for labels, points in frequency
        for timestamp, value in points
    ]

    require(
        all(value > 0 for value in frequencies),
        "Invalid CPU frequency",
    )

    cpu_modes = defaultdict(dict)

    for labels, points in counters:

        cpu = labels["cpu"]
        mode = labels["mode"]

        if mode in ("guest", "guest_nice"):
            continue

        require(
            mode not in cpu_modes[cpu],
            "Duplicate CPU counter series",
        )

        require(
            all(
                b[1] >= a[1]
                for a, b in zip(points, points[1:])
            ),
            "CPU counter reset",
        )

        elapsed = points[-1][0] - points[0][0]

        delta = points[-1][1] - points[0][1]

        cpu_modes[cpu][mode] = delta / elapsed

    require(bool(cpu_modes), "No CPU counters")

    for modes in cpu_modes.values():
        require("idle" in modes, "Missing idle counter")

    total = sum(
        sum(modes.values())
        for modes in cpu_modes.values()
    )

    idle = sum(
        modes["idle"]
        for modes in cpu_modes.values()
    )

    require(
        0 <= idle <= total and total > 0,
        "Invalid CPU utilization counters",
    )

    features = {
        "mean_cpu_frequency_mhz":
            mean(frequencies) / 1_000_000,
        "non_idle_cpu_percent":
            100 * (total - idle) / total,
        "mean_system_load":
            mean(v for t, v in load[0][1]),
        "mean_available_memory_mib":
            mean(v for t, v in memory[0][1])
            / (1024 ** 2),
    }

    return features, start, end


def write_csv(path, rows, columns):

    with path.open("x", newline="") as output:

        writer = csv.DictWriter(
            output,
            fieldnames=columns,
        )

        writer.writeheader()
        writer.writerows(rows)



def reconcile_timestamps(directory, workload, execution, end):
    """Verify event ordering using archived intent timestamps."""

    registration = cc.load(
        directory / "registration-intent.json"
    )

    submission = cc.load(
        directory / "submission-intent.json"
    )

    def aware_timestamp(value):

        require(
            isinstance(value, str),
            "Timestamp must be a string",
        )

        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        require(
            parsed.tzinfo is not None
            and parsed.utcoffset() is not None,
            "Timezone-aware timestamp required",
        )

        return parsed.timestamp()

    def whole_second(value):

        return "." not in value and "," not in value

    created_raw = workload["created_at"]

    started_raw = execution["started_at"]

    registered = aware_timestamp(
        registration["timestamp"]
    )

    submitted = aware_timestamp(
        submission["timestamp"]
    )

    created = aware_timestamp(created_raw)

    started = aware_timestamp(started_raw)

    require(
        math.isfinite(end),
        "Invalid telemetry window end",
    )

    # Independent ordering evidence must remain strict.
    require(
        end <= registered <= submitted,
        "Telemetry or intent ordering violation",
    )

    require(
        registered - end <= 30,
        "Predictive telemetry is too old",
    )

    require(
        end <= created <= end + 30,
        "Invalid database registration timestamp",
    )

    # Whole-second database timestamps may be rounded
    # or truncated relative to precise event records.
    if whole_second(created_raw):

        require(
            math.floor(registered)
            <= created
            <= math.ceil(submitted),
            "Database timestamp conflicts with intent records",
        )

    else:

        require(
            registered <= created <= submitted,
            "Precise database timestamp conflicts with intent",
        )

    require(
        started >= end,
        "Execution predates predictive telemetry",
    )

    # Kubernetes timestamps expressed to whole seconds
    # identify the reported second, not the exact
    # microsecond at which execution began.
    if whole_second(started_raw):

        require(
            submitted < started + 1,
            "Execution predates submission",
        )

    else:

        require(
            submitted <= started,
            "Precise execution timestamp predates submission",
        )

    return {
        "registration_intent_timestamp": registered,
        "submission_intent_timestamp": submitted,
        "database_created_timestamp": created,
        "kubernetes_started_timestamp": started,
        "whole_second_precision_reconciled": (
            created > started or submitted > started
        ),
        "timestamp_validation": "intent_order_verified",
    }


def main():

    require(
        cc.inspect_campaign(ROOT) is None,
        "Campaign incomplete",
    )

    plan = cc.load(ROOT / "plan.json")

    destination = ROOT / "dataset-v1"

    require(
        not destination.exists(),
        "Dataset already exists; refusing overwrite",
    )

    datasets = {
        "development": [],
        "held_out": [],
    }

    diagnostics = {
        "development": [],
        "held_out": [],
    }

    provenance = []

    identities = {
        "workload_id": set(),
        "run_id": set(),
        "measurement_id": set(),
    }

    for slot in plan["experiments"]:

        name = slot["experiment_id"]

        directory = ROOT / "runs" / name

        quality = cc.validate_completed(
            directory,
            slot,
        )

        execution = cc.load(
            directory / "execution-evidence.json"
        )

        measurement = cc.load(
            directory / "energy-measurement.json"
        )

        raw = cc.load(
            directory / "raw-energy-recalculation.json"
        )

        workload = cc.load(
            directory / "workload.json"
        )

        require(
            len(quality["checks"]) == 30,
            "Incomplete quality checks",
        )

        require(
            all(quality["checks"].values()),
            "Quality checks failed",
        )

        require(
            quality["workload_id"] == execution["workload_id"],
            "Workload identity mismatch",
        )

        require(
            quality["run_id"] == execution["run_id"],
            "Run identity mismatch",
        )

        require(
            quality["measurement_id"]
            == measurement["measurement_id"],
            "Measurement identity mismatch",
        )

        require(
            measurement["pod_uid"] == execution["pod_uid"],
            "Pod identity mismatch",
        )

        require(
            measurement["workload_run_id"] == execution["run_id"],
            "Measurement run mismatch",
        )

        require(
            Decimal(str(raw["observed_energy_joules"]))
            == Decimal(str(measurement["observed_energy_joules"])),
            "Energy target mismatch",
        )

        cc.validate_energy(raw)

        for key, seen in identities.items():

            value = quality[key]

            require(value not in seen, "Duplicate " + key)

            seen.add(value)

        archive = cc.load(
            directory / "pre-registration-telemetry.json"
        )

        features, start, end = extract_features(archive)

        timeline = reconcile_timestamps(
            directory,
            workload,
            execution,
            end,
        )

        created = timeline["database_created_timestamp"]

        if timeline["whole_second_precision_reconciled"]:
            print(name, "| timestamp precision reconciled")

        identity = {
            "experiment_id": name,
            "block": slot["block"],
            "execution_profile": slot["execution_profile"],
            "workload_id": quality["workload_id"],
            "run_id": quality["run_id"],
            "measurement_id": quality["measurement_id"],
        }

        feature_row = {
            **identity,
            "cpu_limit_millicores":
                slot["cpu_limit_millicores"],
            "cpu_request_millicores":
                slot["cpu_request_millicores"],
            "memory_limit_mib":
                slot["memory_limit_mib"],
            "planned_duration_seconds":
                slot["planned_duration_seconds"],
            **{
                key: round(value, 8)
                for key, value in features.items()
            },
        }

        target = {
            "experiment_id": name,
            "observed_energy_joules":
                str(raw["observed_energy_joules"]),
        }

        partition = slot["dataset_partition"]

        datasets[partition].append(
            (feature_row, target)
        )

        diagnostics[partition].append({
            "experiment_id": name,
            "coverage_percent": quality["coverage_percent"],
            "observed_duration_seconds":
                raw["observed_duration_seconds"],
            "iterations": quality["iterations"],
            "iterations_per_second":
                quality["iterations_per_second"],
            "sample_count": quality["sample_count"],
            "largest_sample_gap_seconds":
                quality["largest_sample_gap_seconds"],
        })

        provenance.append({
            **identity,
            "partition": partition,
            "evidence_manifest_sha256":
                sha256(directory / "SHA256SUMS"),
            "feature_window_start": start,
            "feature_window_end": end,
            "registration_timestamp": created,
            **timeline,
        })

        print(name, "|", partition, "| VERIFIED")

    require(
        len(datasets["development"]) == 9,
        "Incorrect development size",
    )

    require(
        len(datasets["held_out"]) == 6,
        "Incorrect held-out size",
    )

    staging = Path(tempfile.mkdtemp(
        prefix=".dataset-staging-",
        dir=ROOT,
    ))

    for partition, rows in datasets.items():

        folder = staging / partition

        folder.mkdir(mode=0o700)

        write_csv(
            folder / "predictive-features.csv",
            [row[0] for row in rows],
            IDENTITY_COLUMNS + FEATURE_COLUMNS,
        )

        write_csv(
            folder / "energy-targets.csv",
            [row[1] for row in rows],
            [
                "experiment_id",
                "observed_energy_joules",
            ],
        )

        write_csv(
            folder / "runtime-diagnostics.csv",
            diagnostics[partition],
            list(diagnostics[partition][0]),
        )

    metadata = {
        "campaign_id": plan["campaign_id"],
        "plan_sha256": cc.PLAN_HASH,
        "accepted_experiments": 15,
        "development_observations": 9,
        "held_out_observations": 6,
        "predictor_columns": FEATURE_COLUMNS,
        "identity_columns_not_predictors": IDENTITY_COLUMNS,
        "target": "observed_energy_joules",
        "energy_scope": "attributed_cpu_package",
        "target_is_extrapolated": False,
        "historical_pilots_included": False,
        "runtime_diagnostics_are_predictors": False,
        "training_authorized": False,
        "model_qualified": False,
        "timestamp_validation_policy": "strict_intent_order_precision_aware",
        "provenance": provenance,
    }

    (staging / "dataset-metadata.json").write_text(
        json.dumps(metadata, indent=2, allow_nan=False)
        + "\n"
    )

    with (staging / "SHA256SUMS").open("x") as output:

        for path in sorted(staging.rglob("*")):

            if path.is_file() and path.name != "SHA256SUMS":

                output.write(
                    f"{sha256(path)}  "
                    f"{path.relative_to(staging)}\n"
                )

    require(
        not destination.exists(),
        "Dataset destination already exists",
    )

    staging.rename(destination)

    print("\n===== DATASET SUMMARY =====")
    print("Accepted experiments: 15")
    print("Development observations: 9")
    print("Held-out observations: 6")
    print("Predictive features:", len(FEATURE_COLUMNS))
    print("Training authorized: False")
    print("Model qualified: False")
    print("Dataset:", destination)
    print("CAMPAIGN DATASET CONSTRUCTION PASSED")


if __name__ == "__main__":
    main()
