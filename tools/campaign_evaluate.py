"""Evaluate the frozen campaign model without retraining."""

import argparse
import csv
import json
import math
import re
import tempfile

from collections import Counter
from pathlib import Path

import numpy as np

from tools import campaign_train as ml


ROOT = Path("evidence/campaign-v1")
DATASET = ROOT / "dataset-v1"
MODEL = ROOT / "model-v1"

IDS = [f"C{i:02d}" for i in range(10, 16)]


def require(condition, message):

    if not condition:
        raise ValueError(message)


def verify_manifest(root, expected):

    require(
        root.is_dir() and not root.is_symlink(),
        "Invalid evidence directory",
    )

    manifest = root / "SHA256SUMS"

    ml.digest(manifest)

    entries = {}

    for line in manifest.read_text().splitlines():

        match = re.fullmatch(
            r"([0-9a-f]{64})  ([A-Za-z0-9_./-]+)",
            line,
        )

        require(match is not None, "Invalid manifest")

        digest, name = match.groups()

        require(
            name not in entries,
            "Duplicate manifest entry",
        )

        entries[name] = digest

    require(
        set(entries) == set(expected),
        "Unexpected manifest inventory",
    )

    for name, digest in entries.items():

        path = root / name

        require(
            not any(
                parent.is_symlink()
                for parent in path.parents
                if parent != root.parent
            ),
            "Symlinked evidence directory",
        )

        require(
            ml.digest(path) == digest,
            f"Checksum mismatch: {name}",
        )

    return ml.digest(manifest)


def validate_frozen_model(artifact):

    require(
        artifact["development_ids"] == [
            f"C{i:02d}" for i in range(1, 10)
        ],
        "Development identity mismatch",
    )

    require(
        artifact["development_observations"] == 9
        and artifact["held_out_observations_used"] == 0,
        "Training partition violation",
    )

    require(
        artifact["development_training_authorized"] is True
        and artifact["held_out_evaluated"] is False
        and artifact["model_qualified"] is False
        and artifact["production_execution_authorized"] is False,
        "Unexpected authorization state",
    )

    require(
        artifact["predictor_schema"] == ml.FEATURES,
        "Unexpected predictor schema",
    )

    require(
        artifact["target"] == ml.TARGET
        and artifact["energy_scope"] ==
        "attributed_cpu_package",
        "Unexpected energy scope",
    )

    require(
        artifact["selected_model"] == "profile_median"
        and artifact["model"]["type"] == "profile_median",
        "Unexpected frozen model",
    )

    require(
        artifact["model"] == artifact["reference_baseline"],
        "Selected estimator differs from frozen baseline",
    )

    require(
        artifact["supported_cpu_limits"] == list(ml.PROFILES)
        and artifact["planned_duration_seconds"] == 120,
        "Unsupported model domain",
    )

    values = artifact["model"]["median_energy_joules"]

    require(
        set(values) == {"250", "500", "1000"},
        "Invalid profile energy table",
    )

    require(
        all(
            math.isfinite(value) and value > 0
            for value in values.values()
        ),
        "Invalid frozen energy prediction",
    )


def validate_held_out(x, y, groups):

    require(
        x.shape == (6, len(ml.FEATURES))
        and y.shape == (6,)
        and groups.shape == (6,),
        "Unexpected held-out dimensions",
    )

    require(
        np.isfinite(x).all()
        and np.isfinite(y).all(),
        "Nonfinite evaluation data",
    )

    require(
        np.all(x >= 0)
        and np.all(y > 0),
        "Invalid evaluation values",
    )

    require(
        np.all(x[:, 1] == 250)
        and np.all(x[:, 2] == 128)
        and np.all(x[:, 3] == 120),
        "Controlled configuration mismatch",
    )

    require(
        np.all(x[:, 4] > 0)
        and np.all(x[:, 5] <= 100)
        and np.all(x[:, 7] > 0),
        "Invalid telemetry values",
    )

    require(
        Counter(x[:, 0]) == {
            250: 2,
            500: 2,
            1000: 2,
        },
        "Unexpected CPU profile distribution",
    )

    require(
        len(set(groups)) == 2,
        "Expected two held-out blocks",
    )

    for group in set(groups):

        require(
            sorted(x[groups == group, 0])
            == list(ml.PROFILES),
            "Incomplete held-out block",
        )


def load_held_out(plan):

    def read(name, columns):

        with (DATASET / "held_out" / name).open(
            newline=""
        ) as source:

            reader = csv.DictReader(source)

            require(
                reader.fieldnames == columns,
                "Unexpected CSV schema",
            )

            rows = list(reader)

        require(len(rows) == 6, "Invalid row count")

        result = {
            row["experiment_id"]: row
            for row in rows
        }

        require(
            set(result) == set(IDS),
            "Held-out identity mismatch",
        )

        return result

    features = read(
        "predictive-features.csv",
        ml.IDENTITIES + ml.FEATURES,
    )

    targets = read(
        "energy-targets.csv",
        ["experiment_id", ml.TARGET],
    )

    slots = {
        slot["experiment_id"]: slot
        for slot in plan["experiments"]
    }

    for name in IDS:

        row = features[name]
        slot = slots[name]

        require(
            slot["dataset_partition"] == "held_out"
            and row["block"] == str(slot["block"])
            and row["execution_profile"] ==
            slot["execution_profile"],
            "Registered experiment mismatch",
        )

        for key in ml.FEATURES[:4]:

            require(
                float(row[key]) == float(slot[key]),
                f"Registered configuration mismatch: {key}",
            )

    for key in (
        "workload_id",
        "run_id",
        "measurement_id",
    ):

        require(
            len({
                features[name][key] for name in IDS
            }) == 6,
            "Duplicate identity",
        )

    x = np.asarray([
        [
            float(features[name][column])
            for column in ml.FEATURES
        ]
        for name in IDS
    ])

    y = np.asarray([
        float(targets[name][ml.TARGET])
        for name in IDS
    ])

    groups = np.asarray([
        features[name]["block"]
        for name in IDS
    ])

    validate_held_out(x, y, groups)

    return x, y, groups


def evaluate(model, x, y, groups):

    validate_held_out(x, y, groups)

    predicted = ml.predict(model, x)

    require(
        np.all(predicted > 0),
        "Nonpositive energy prediction",
    )

    overall = ml.metrics(y, predicted)

    error = predicted - y

    overall["maximum_absolute_error_joules"] = float(
        np.max(np.abs(error))
    )

    profiles = {}

    for cpu in ml.PROFILES:

        mask = x[:, 0] == cpu

        profiles[str(cpu)] = {
            "observations": int(mask.sum()),
            "mean_measured_joules": float(
                y[mask].mean()
            ),
            "mean_predicted_joules": float(
                predicted[mask].mean()
            ),
            **ml.metrics(y[mask], predicted[mask]),
        }

    records = []

    for i, name in enumerate(IDS):

        records.append({
            "experiment_id": name,
            "block": str(groups[i]),
            "cpu_limit_millicores": int(x[i, 0]),
            "measured_energy_joules": float(y[i]),
            "predicted_energy_joules": float(predicted[i]),
            "absolute_error_joules": float(abs(error[i])),
            "absolute_percentage_error": float(
                100 * abs(error[i]) / y[i]
            ),
        })

    return {
        "overall_metrics": overall,
        "profile_metrics": profiles,
        "predictions": records,
    }


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--authorize-held-out-evaluation",
        action="store_true",
    )

    args = parser.parse_args()

    require(
        args.authorize_held_out_evaluation,
        "Evaluation requires explicit authorization",
    )

    destination = ROOT / "evaluation-v1"

    require(
        not destination.exists(),
        "Evaluation already exists; refusing overwrite",
    )

    model_hash = verify_manifest(
        MODEL,
        {
            "model.json",
            "feature-analysis.json",
            "cross-validation.json",
        },
    )

    model_sha = ml.digest(MODEL / "model.json")

    artifact = ml.read_json(MODEL / "model.json")

    validate_frozen_model(artifact)

    cv = ml.read_json(
        MODEL / "cross-validation.json"
    )

    require(
        cv["selected_model"] == artifact["selected_model"]
        and cv["held_out_observations_used"] == 0,
        "Model selection evidence mismatch",
    )

    expected = {"dataset-metadata.json"}

    for partition in ("development", "held_out"):

        for name in (
            "predictive-features.csv",
            "energy-targets.csv",
            "runtime-diagnostics.csv",
        ):

            expected.add(f"{partition}/{name}")

    dataset_hash = verify_manifest(DATASET, expected)

    require(
        dataset_hash ==
        artifact["dataset_manifest_sha256"],
        "Dataset differs from frozen training reference",
    )

    require(
        ml.digest(ROOT / "plan.json")
        == artifact["plan_sha256"],
        "Campaign plan changed",
    )

    plan = ml.read_json(ROOT / "plan.json")

    x, y, groups = load_held_out(plan)

    # Evaluation only: no fit, training or model selection.
    results = evaluate(
        artifact["model"],
        x,
        y,
        groups,
    )

    baseline = ml.predict(
        artifact["reference_baseline"],
        x,
    )

    baseline_metrics = ml.metrics(y, baseline)

    require(
        baseline_metrics["mae_joules"]
        == results["overall_metrics"]["mae_joules"],
        "Frozen baseline comparison mismatch",
    )

    report = {
        "evaluation_version": 1,
        "campaign_id": artifact["campaign_id"],
        "selected_model": artifact["selected_model"],
        "model_manifest_sha256": model_hash,
        "model_sha256": model_sha,
        "dataset_manifest_sha256": dataset_hash,
        "held_out_ids": IDS,
        "held_out_observations": 6,
        "training_performed": False,
        "model_reselected": False,
        "development_cv_mae_joules":
            cv["selected_mae"],
        "reference_baseline_metrics": baseline_metrics,
        **results,
        "model_qualified": False,
        "production_execution_authorized": False,
        "limitations": [
            "Single physical x86 machine",
            "Six held-out observations",
            "Two observations per CPU profile",
            "Fixed benchmark duration and memory limits",
            "Attributed CPU-package energy only",
            "No demonstrated improvement over baseline",
            "Production reliability not established",
        ],
    }

    staging = Path(tempfile.mkdtemp(
        prefix=".evaluation-staging-",
        dir=ROOT,
    ))

    ml.write_json(
        staging / "evaluation.json",
        report,
    )

    records = results["predictions"]

    with (staging / "predictions.csv").open(
        "x", newline=""
    ) as output:

        writer = csv.DictWriter(
            output,
            fieldnames=list(records[0]),
        )

        writer.writeheader()
        writer.writerows(records)

    with (staging / "SHA256SUMS").open("x") as output:

        for path in sorted(staging.iterdir()):

            if path.name != "SHA256SUMS":

                output.write(
                    f"{ml.digest(path)}  {path.name}\n"
                )

    require(
        ml.digest(MODEL / "model.json") == model_sha,
        "Frozen model was modified",
    )

    require(
        not destination.exists(),
        "Evaluation destination already exists",
    )

    staging.rename(destination)

    print("\n===== FROZEN PROFILE ENERGY ESTIMATES =====")

    for cpu, joules in sorted(
        artifact["model"]["median_energy_joules"].items(),
        key=lambda item: int(item[0]),
    ):

        print(f"CPU {cpu}m: {joules:.6f} J")

    print("\n===== HELD-OUT PREDICTIONS =====")

    for row in records:

        print(
            row["experiment_id"],
            "| CPU:", row["cpu_limit_millicores"],
            "| Actual:", round(row["measured_energy_joules"], 6),
            "| Predicted:", round(row["predicted_energy_joules"], 6),
            "| Error %:", round(
                row["absolute_percentage_error"], 4
            ),
        )

    print("\n===== INDEPENDENT EVALUATION METRICS =====")

    for name, value in results["overall_metrics"].items():

        print(name, ":", round(value, 6))

    print("\n===== PER-PROFILE EVALUATION =====")

    for cpu, values in results["profile_metrics"].items():

        print(
            "CPU", cpu,
            "| MAE:", round(values["mae_joules"], 6),
            "| MAPE:", round(values["mape_percent"], 4),
            "%",
        )

    print("\nHeld-out observations: 6")
    print("Model retrained: False")
    print("Frozen model unchanged: True")
    print("Model qualified: False")
    print("Production execution authorized: False")
    print("Evaluation archive:", destination)
    print("HELD-OUT EVALUATION COMPLETED")


if __name__ == "__main__":
    main()
