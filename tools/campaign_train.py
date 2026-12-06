"""Development-only energy model training and selection."""

import argparse
import csv
import hashlib
import json
import re
import tempfile

from pathlib import Path
from collections import Counter
from statistics import median

import numpy as np
import sklearn

from sklearn.linear_model import LinearRegression, Ridge
from sklearn.preprocessing import StandardScaler


ROOT = Path("evidence/campaign-v1")
DATASET = ROOT / "dataset-v1"

FEATURES = [
    "cpu_limit_millicores",
    "cpu_request_millicores",
    "memory_limit_mib",
    "planned_duration_seconds",
    "mean_cpu_frequency_mhz",
    "non_idle_cpu_percent",
    "mean_system_load",
    "mean_available_memory_mib",
]

IDENTITIES = [
    "experiment_id",
    "block",
    "execution_profile",
    "workload_id",
    "run_id",
    "measurement_id",
]

RIDGE_FEATURES = [
    FEATURES[0],
    *FEATURES[4:],
]

PROFILES = (250, 500, 1000)

CANDIDATES = (
    "profile_median",
    "linear_cpu",
    "ridge_telemetry",
)

RIDGE_ALPHA = 1.0

TARGET = "observed_energy_joules"


def require(condition, message):

    if not condition:
        raise ValueError(message)


def digest(path):

    require(
        path.is_file() and not path.is_symlink(),
        f"Invalid file: {path}",
    )

    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path):

    return json.loads(path.read_text())


def write_json(path, value):

    with path.open("x") as output:

        json.dump(
            value,
            output,
            indent=2,
            allow_nan=False,
        )

        output.write("\n")


def load_development(root):

    manifest = root / "SHA256SUMS"

    entries = {}

    for line in manifest.read_text().splitlines():

        match = re.fullmatch(
            r"([0-9a-f]{64})  ([A-Za-z0-9_./-]+)",
            line,
        )

        require(match is not None, "Invalid manifest")

        value, name = match.groups()

        require(
            name not in entries,
            "Duplicate manifest entry",
        )

        entries[name] = value

    expected = {"dataset-metadata.json"}

    for partition in ("development", "held_out"):

        for name in (
            "predictive-features.csv",
            "energy-targets.csv",
            "runtime-diagnostics.csv",
        ):

            expected.add(f"{partition}/{name}")

    require(
        set(entries) == expected,
        "Unexpected dataset manifest inventory",
    )

    # No held-out feature or target files are opened.
    for name in (
        "dataset-metadata.json",
        "development/predictive-features.csv",
        "development/energy-targets.csv",
    ):

        require(
            digest(root / name) == entries[name],
            f"Checksum mismatch: {name}",
        )

    metadata = read_json(
        root / "dataset-metadata.json"
    )

    require(
        metadata["predictor_columns"] == FEATURES,
        "Predictor schema mismatch",
    )

    require(
        metadata["accepted_experiments"] == 15
        and metadata["development_observations"] == 9
        and metadata["held_out_observations"] == 6,
        "Unexpected dataset size",
    )

    require(
        metadata["target"] == TARGET
        and metadata["energy_scope"] ==
        "attributed_cpu_package",
        "Unexpected prediction target",
    )

    require(
        metadata["target_is_extrapolated"] is False
        and metadata["historical_pilots_included"] is False
        and metadata["runtime_diagnostics_are_predictors"]
        is False,
        "Dataset policy violation",
    )

    require(
        metadata["training_authorized"] is False
        and metadata["model_qualified"] is False,
        "Unexpected dataset authorization state",
    )

    def read_csv(name, columns):

        path = root / "development" / name

        with path.open(newline="") as source:

            reader = csv.DictReader(source)

            require(
                reader.fieldnames == columns,
                f"Unexpected schema: {name}",
            )

            rows = list(reader)

        require(
            len(rows) == 9,
            f"Unexpected row count: {name}",
        )

        return rows

    features = read_csv(
        "predictive-features.csv",
        IDENTITIES + FEATURES,
    )

    targets = read_csv(
        "energy-targets.csv",
        ["experiment_id", TARGET],
    )

    ids = [
        f"C{i:02d}"
        for i in range(1, 10)
    ]

    feature_map = {
        row["experiment_id"]: row
        for row in features
    }

    target_map = {
        row["experiment_id"]: float(row[TARGET])
        for row in targets
    }

    require(
        set(feature_map) == set(target_map) == set(ids),
        "Development experiment identity mismatch",
    )

    for key in (
        "workload_id",
        "run_id",
        "measurement_id",
    ):

        require(
            len({row[key] for row in features}) == 9,
            f"Duplicate identity: {key}",
        )

    x = np.asarray([
        [float(feature_map[i][f]) for f in FEATURES]
        for i in ids
    ])

    y = np.asarray([
        target_map[i]
        for i in ids
    ])

    groups = np.asarray([
        feature_map[i]["block"]
        for i in ids
    ])

    validate_arrays(x, y, groups)

    # Verify that the three experimental blocks
    # match the registered C01-C09 order.
    for start in (0, 3, 6):

        require(
            len(set(groups[start:start + 3])) == 1,
            "Campaign block order mismatch",
        )

    return x, y, groups, ids, metadata


def validate_arrays(x, y, groups):

    require(
        x.shape == (9, len(FEATURES)),
        "Invalid feature matrix shape",
    )

    require(
        y.shape == (9,),
        "Invalid target shape",
    )

    require(
        np.isfinite(x).all()
        and np.isfinite(y).all(),
        "Nonfinite model data",
    )

    require(
        np.all(y > 0)
        and np.all(x >= 0),
        "Invalid feature or energy value",
    )

    require(
        np.all(x[:, 5] <= 100),
        "Invalid CPU utilization",
    )

    require(
        np.all(x[:, 4] > 0)
        and np.all(x[:, 7] > 0),
        "Invalid frequency or memory",
    )

    require(
        np.all(x[:, 1] == 250)
        and np.all(x[:, 2] == 128)
        and np.all(x[:, 3] == 120),
        "Unexpected controlled resource settings",
    )

    require(
        Counter(x[:, 0]) == {
            250: 3,
            500: 3,
            1000: 3,
        },
        "Unexpected profile distribution",
    )

    unique = sorted(set(groups))

    require(
        len(unique) == 3,
        "Expected three development blocks",
    )

    for group in unique:

        require(
            sorted(x[groups == group, 0])
            == list(PROFILES),
            "Incomplete experimental block",
        )


def fit_model(name, x, y):

    require(
        name in CANDIDATES,
        "Unknown candidate model",
    )

    if name == "profile_median":

        values = {}

        for cpu in PROFILES:

            observed = y[x[:, 0] == cpu]

            require(
                len(observed) > 0,
                "Missing CPU profile",
            )

            values[str(cpu)] = float(
                median(observed)
            )

        return {
            "type": name,
            "median_energy_joules": values,
        }

    columns = (
        [FEATURES[0]]
        if name == "linear_cpu"
        else RIDGE_FEATURES
    )

    indices = [
        FEATURES.index(col)
        for col in columns
    ]

    subset = x[:, indices]

    # Fit preprocessing inside each training fold.
    scaler = StandardScaler()

    scaled = scaler.fit_transform(subset)

    estimator = (
        LinearRegression()
        if name == "linear_cpu"
        else Ridge(alpha=RIDGE_ALPHA)
    )

    estimator.fit(scaled, y)

    return {
        "type": name,
        "features": columns,
        "mean": scaler.mean_.tolist(),
        "scale": scaler.scale_.tolist(),
        "coefficients": estimator.coef_.tolist(),
        "intercept": float(estimator.intercept_),
        "alpha": (
            RIDGE_ALPHA
            if name == "ridge_telemetry"
            else None
        ),
    }


def predict(model, x):

    require(
        np.isfinite(x).all(),
        "Invalid prediction input",
    )

    require(
        x.ndim == 2
        and x.shape[1] == len(FEATURES),
        "Unexpected prediction shape",
    )

    require(
        all(cpu in PROFILES for cpu in x[:, 0]),
        "Unsupported CPU profile",
    )

    if model["type"] == "profile_median":

        values = [
            model["median_energy_joules"][
                str(int(cpu))
            ]
            for cpu in x[:, 0]
        ]

        result = np.asarray(values)

    else:

        require(
            model["type"] in CANDIDATES[1:],
            "Unknown model type",
        )

        indices = [
            FEATURES.index(name)
            for name in model["features"]
        ]

        mean = np.asarray(model["mean"])

        scale = np.asarray(model["scale"])

        coefficients = np.asarray(
            model["coefficients"]
        )

        require(
            np.all(scale > 0),
            "Invalid feature scale",
        )

        transformed = (
            x[:, indices] - mean
        ) / scale

        result = (
            transformed @ coefficients
            + model["intercept"]
        )

    require(
        np.isfinite(result).all(),
        "Nonfinite energy prediction",
    )

    # Energy predictions cannot be negative.
    return np.maximum(result, 0.0)


def metrics(y, predicted):

    require(
        y.shape == predicted.shape
        and y.size > 0,
        "Invalid evaluation shape",
    )

    require(
        np.all(y > 0)
        and np.isfinite(predicted).all(),
        "Invalid evaluation values",
    )

    error = predicted - y

    return {
        "mae_joules": float(
            np.mean(np.abs(error))
        ),
        "rmse_joules": float(
            np.sqrt(np.mean(error ** 2))
        ),
        "mape_percent": float(
            100 * np.mean(np.abs(error) / y)
        ),
        "mean_bias_joules": float(
            np.mean(error)
        ),
    }


def cross_validate(x, y, groups, ids):

    validate_arrays(x, y, groups)

    results = {}

    for name in CANDIDATES:

        predictions = np.full(
            len(y),
            np.nan,
        )

        folds = []

        for group in sorted(set(groups)):

            test = groups == group

            train = ~test

            require(
                train.sum() == 6
                and test.sum() == 3,
                "Invalid cross-validation fold",
            )

            model = fit_model(
                name,
                x[train],
                y[train],
            )

            predicted = predict(
                model,
                x[test],
            )

            predictions[test] = predicted

            folds.append({
                "validation_block": str(group),
                "training_ids": [
                    ids[i]
                    for i in np.flatnonzero(train)
                ],
                "validation_ids": [
                    ids[i]
                    for i in np.flatnonzero(test)
                ],
                "metrics": metrics(
                    y[test],
                    predicted,
                ),
            })

        require(
            np.isfinite(predictions).all(),
            "Missing validation predictions",
        )

        results[name] = {
            "metrics": metrics(y, predictions),
            "folds": folds,
            "out_of_fold_predictions": [
                {
                    "experiment_id": name_id,
                    "actual_joules": float(actual),
                    "predicted_joules": float(predicted),
                }
                for name_id, actual, predicted
                in zip(ids, y, predictions)
            ],
        }

    return results


def select_model(results):

    # Exact ties favor the simpler model.
    return min(
        CANDIDATES,
        key=lambda name: (
            results[name]["metrics"]["mae_joules"],
            CANDIDATES.index(name),
        ),
    )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--authorize-development-training",
        action="store_true",
    )

    args = parser.parse_args()

    require(
        args.authorize_development_training,
        "Development training requires authorization",
    )

    destination = ROOT / "model-v1"

    require(
        not destination.exists(),
        "Model archive already exists",
    )

    x, y, groups, ids, metadata = (
        load_development(DATASET)
    )

    require(
        digest(ROOT / "plan.json")
        == metadata["plan_sha256"],
        "Campaign plan checksum mismatch",
    )

    print("\n===== DEVELOPMENT FEATURE ANALYSIS =====")

    analysis = {}

    for index, name in enumerate(FEATURES):

        values = x[:, index]

        analysis[name] = {
            "minimum": float(values.min()),
            "maximum": float(values.max()),
            "mean": float(values.mean()),
            "standard_deviation": float(
                values.std()
            ),
            "constant": bool(
                np.ptp(values) == 0
            ),
        }

        print(
            name,
            "| mean:", round(values.mean(), 6),
            "| constant:", np.ptp(values) == 0,
        )

    print("\n===== DEVELOPMENT BLOCK VALIDATION =====")

    for group in sorted(set(groups)):

        print(
            "Block:", group,
            "| profiles:",
            x[groups == group, 0].tolist(),
        )

    print("\n===== MODEL CROSS-VALIDATION =====")

    results = cross_validate(
        x, y, groups, ids
    )

    for name in CANDIDATES:

        result = results[name]["metrics"]

        print(
            name,
            "| MAE:", round(result["mae_joules"], 6),
            "| RMSE:", round(result["rmse_joules"], 6),
            "| MAPE:", round(result["mape_percent"], 4),
            "%",
        )

    selected = select_model(results)

    baseline_mae = results[
        "profile_median"
    ]["metrics"]["mae_joules"]

    selected_mae = results[
        selected
    ]["metrics"]["mae_joules"]

    improvement = (
        100 * (baseline_mae - selected_mae)
        / baseline_mae
        if baseline_mae > 0
        else None
    )

    print("\n===== FINAL DEVELOPMENT MODEL =====")

    print("Selected model:", selected)
    print("Reference MAE:", baseline_mae)
    print("Selected MAE:", selected_mae)
    print("MAE improvement percent:", improvement)

    model = fit_model(selected, x, y)

    baseline = fit_model(
        "profile_median",
        x,
        y,
    )

    artifact = {
        "artifact_version": 1,
        "campaign_id": metadata["campaign_id"],
        "plan_sha256": metadata["plan_sha256"],
        "dataset_manifest_sha256":
            digest(DATASET / "SHA256SUMS"),
        "development_ids": ids,
        "development_observations": 9,
        "held_out_observations_used": 0,
        "predictor_schema": FEATURES,
        "target": TARGET,
        "energy_scope": "attributed_cpu_package",
        "supported_cpu_limits": list(PROFILES),
        "planned_duration_seconds": 120,
        "model": model,
        "reference_baseline": baseline,
        "selection_metric": "out_of_fold_mae_joules",
        "selected_model": selected,
        "ridge_alpha": RIDGE_ALPHA,
        "negative_predictions_clipped_to_zero": True,
        "numpy_version": np.__version__,
        "sklearn_version": sklearn.__version__,
        "development_training_authorized": True,
        "held_out_evaluated": False,
        "model_qualified": False,
        "production_execution_authorized": False,
    }

    # Check JSON model serialization without pickle.
    roundtrip = json.loads(
        json.dumps(artifact, allow_nan=False)
    )

    require(
        np.allclose(
            predict(model, x),
            predict(roundtrip["model"], x),
        ),
        "Model serialization mismatch",
    )

    staging = Path(
        tempfile.mkdtemp(
            prefix=".model-staging-",
            dir=ROOT,
        )
    )

    write_json(
        staging / "model.json",
        artifact,
    )

    write_json(
        staging / "feature-analysis.json",
        analysis,
    )

    write_json(
        staging / "cross-validation.json",
        {
            "validation_strategy":
                "leave_one_block_out",
            "development_observations": 9,
            "held_out_observations_used": 0,
            "selection_metric": "MAE",
            "selected_model": selected,
            "baseline_mae": baseline_mae,
            "selected_mae": selected_mae,
            "improvement_percent": improvement,
            "candidates": results,
        },
    )

    with (staging / "SHA256SUMS").open("x") as output:

        for path in sorted(staging.iterdir()):

            if path.name != "SHA256SUMS":

                output.write(
                    f"{digest(path)}  {path.name}\n"
                )

    require(
        not destination.exists(),
        "Model destination already exists",
    )

    staging.rename(destination)

    print("\nModel directory:", destination)
    print("Development observations used: 9")
    print("Held-out observations used: 0")
    print("Model frozen: True")
    print("Model qualified: False")
    print("Production execution authorized: False")
    print("DEVELOPMENT MODEL TRAINING PASSED")


if __name__ == "__main__":
    main()
