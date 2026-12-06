"""Read-only, research-scoped energy and carbon advisory."""

import argparse
import math
import tempfile

from pathlib import Path

from tools import campaign_train as ml
from tools import campaign_evaluate as ev
from tools import campaign_controller as cc


ROOT = Path("evidence/campaign-v1")

MODEL = ROOT / "model-v1"
DATASET = ROOT / "dataset-v1"
EVALUATION = ROOT / "evaluation-v1"


def require(condition, message):

    if not condition:
        raise ValueError(message)


def load_verified_model():

    model_hash = ev.verify_manifest(
        MODEL,
        {
            "model.json",
            "cross-validation.json",
            "feature-analysis.json",
        },
    )

    evaluation_hash = ev.verify_manifest(
        EVALUATION,
        {
            "evaluation.json",
            "predictions.csv",
        },
    )

    expected = {"dataset-metadata.json"}

    for partition in ("development", "held_out"):

        for name in (
            "predictive-features.csv",
            "energy-targets.csv",
            "runtime-diagnostics.csv",
        ):

            expected.add(f"{partition}/{name}")

    dataset_hash = ev.verify_manifest(
        DATASET,
        expected,
    )

    artifact = ml.read_json(
        MODEL / "model.json"
    )

    evaluation = ml.read_json(
        EVALUATION / "evaluation.json"
    )

    ev.validate_frozen_model(artifact)

    require(
        cc.inspect_campaign(ROOT) is None,
        "Campaign incomplete",
    )

    require(
        ml.digest(ROOT / "plan.json")
        == artifact["plan_sha256"],
        "Campaign plan mismatch",
    )

    require(
        ml.digest(ROOT / "runtime-baseline.json")
        == cc.BASELINE_HASH,
        "Runtime baseline mismatch",
    )

    require(
        evaluation["model_sha256"]
        == ml.digest(MODEL / "model.json"),
        "Evaluation model mismatch",
    )

    require(
        evaluation["model_manifest_sha256"]
        == model_hash,
        "Model manifest mismatch",
    )

    require(
        artifact["dataset_manifest_sha256"]
        == evaluation["dataset_manifest_sha256"]
        == dataset_hash,
        "Dataset provenance mismatch",
    )

    require(
        artifact["campaign_id"]
        == evaluation["campaign_id"],
        "Campaign identity mismatch",
    )

    require(
        evaluation["held_out_ids"] == ev.IDS
        and evaluation["held_out_observations"] == 6,
        "Evaluation identity mismatch",
    )

    require(
        evaluation["training_performed"] is False
        and evaluation["model_reselected"] is False
        and evaluation["model_qualified"] is False
        and evaluation["production_execution_authorized"]
        is False,
        "Evaluation policy violation",
    )

    plan = ml.read_json(ROOT / "plan.json")

    x, y, groups = ev.load_held_out(plan)

    reproduced = ev.evaluate(
        artifact["model"],
        x,
        y,
        groups,
    )

    for key in (
        "overall_metrics",
        "profile_metrics",
        "predictions",
    ):

        require(
            reproduced[key] == evaluation[key],
            f"Evaluation reproduction mismatch: {key}",
        )

    return artifact, evaluation, {
        "model_manifest_sha256": model_hash,
        "evaluation_manifest_sha256": evaluation_hash,
        "dataset_manifest_sha256": dataset_hash,
    }


def predict_energy(
    model,
    cpu_limit_millicores,
    cpu_request_millicores=250,
    memory_limit_mib=128,
    duration_seconds=120,
):

    require(
        model["type"] == "profile_median",
        "Unsupported energy model",
    )

    require(
        type(cpu_limit_millicores) is int
        and cpu_limit_millicores in (250, 500, 1000),
        "Unsupported CPU limit",
    )

    require(
        cpu_request_millicores == 250,
        "Unsupported CPU request",
    )

    require(
        memory_limit_mib == 128,
        "Unsupported memory limit",
    )

    require(
        duration_seconds == 120,
        "Unsupported benchmark duration",
    )

    value = model["median_energy_joules"][
        str(cpu_limit_millicores)
    ]

    require(
        math.isfinite(value) and value > 0,
        "Invalid energy prediction",
    )

    return float(value)


def estimate_carbon(
    energy_joules,
    carbon_intensity_gco2_per_kwh,
):

    require(
        math.isfinite(energy_joules)
        and energy_joules >= 0,
        "Invalid energy value",
    )

    require(
        math.isfinite(carbon_intensity_gco2_per_kwh)
        and carbon_intensity_gco2_per_kwh >= 0,
        "Invalid carbon intensity",
    )

    energy_kwh = energy_joules / 3_600_000

    return (
        energy_kwh
        * carbon_intensity_gco2_per_kwh
    )


def build_advice(
    artifact,
    evaluation,
    cpu_limit,
    carbon_intensity=None,
):

    energy = predict_energy(
        artifact["model"],
        cpu_limit,
    )

    profile = evaluation["profile_metrics"][
        str(cpu_limit)
    ]

    result = {
        "status": "research_advisory_only",
        "model": artifact["selected_model"],
        "cpu_limit_millicores": cpu_limit,
        "cpu_request_millicores": 250,
        "memory_limit_mib": 128,
        "duration_seconds": 120,
        "predicted_energy_joules": energy,
        "energy_scope": "attributed_cpu_package",
        "held_out_profile_mae_joules":
            profile["mae_joules"],
        "held_out_profile_mape_percent":
            profile["mape_percent"],
        "held_out_profile_observations":
            profile["observations"],
        "confidence_interval_available": False,
        "runtime_environment_verified": False,
        "production_qualified": False,
        "execution_authorized": False,
        "scope_warning": (
            "Applicable only to the controlled campaign "
            "benchmark and recorded hardware conditions."
        ),
    }

    if carbon_intensity is not None:

        result["carbon_intensity_gco2_per_kwh"] = (
            carbon_intensity
        )

        result["estimated_carbon_grams"] = (
            estimate_carbon(energy, carbon_intensity)
        )

        result["carbon_intensity_source"] = (
            "caller_supplied_scenario"
        )

        result["carbon_is_live_measurement"] = False

    return result


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--carbon-intensity",
        type=float,
        default=None,
    )

    parser.add_argument(
        "--archive",
        action="store_true",
    )

    args = parser.parse_args()

    artifact, evaluation, provenance = (
        load_verified_model()
    )

    records = [
        build_advice(
            artifact,
            evaluation,
            cpu,
            args.carbon_intensity,
        )
        for cpu in (250, 500, 1000)
    ]

    report = {
        "advisory_version": 1,
        "selected_model": artifact["selected_model"],
        "research_evaluation_verified": True,
        "qualification_scope":
            "controlled_benchmark_research_only",
        "production_qualified": False,
        "execution_authorized": False,
        "live_runtime_verified": False,
        "overall_metrics":
            evaluation["overall_metrics"],
        "provenance": provenance,
        "predictions": records,
        "limitations": [
            "Single physical machine",
            "Nine development observations",
            "Six held-out observations",
            "All held-out predictions overestimated energy",
            "No formal uncertainty interval",
            "No production qualification threshold established",
            "Energy estimates do not compare equal useful work",
        ],
    }

    if args.archive:

        destination = ROOT / "advisory-v1"

        require(
            not destination.exists(),
            "Advisory archive already exists",
        )

        staging = Path(tempfile.mkdtemp(
            prefix=".advisory-staging-",
            dir=ROOT,
        ))

        ml.write_json(
            staging / "advisory.json",
            report,
        )

        with (staging / "SHA256SUMS").open("x") as out:

            out.write(
                f'{ml.digest(staging / "advisory.json")}'
                '  advisory.json\n'
            )

        staging.rename(destination)

        print("Advisory archive:", destination)

    print("\n===== ENERGY ADVISORY RESULTS =====")

    for row in records:

        print(
            "CPU:", row["cpu_limit_millicores"],
            "| Energy:",
            round(row["predicted_energy_joules"], 6),
            "J",
        )

        if "estimated_carbon_grams" in row:

            print(
                "Scenario carbon:",
                round(row["estimated_carbon_grams"], 9),
                "gCO2",
            )

    print("\nResearch evaluation verified: True")
    print("Production qualified: False")
    print("Execution authorized: False")
    print("New workloads submitted: 0")
    print("ENERGY ADVISORY VERIFICATION PASSED")


if __name__ == "__main__":
    main()
