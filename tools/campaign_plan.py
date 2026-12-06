"""Reproducible, non-executing CarbonFlow research planner."""

import argparse
import hashlib
import json
import random

from pathlib import Path


CAMPAIGN_ID = "carbonflow-profile-campaign-v1"
SEED = 20261128

PROFILES = {
    250: "energy-benchmark-cpu250",
    500: "energy-benchmark",
    1000: "energy-benchmark-cpu1000",
}


def build_plan(seed=SEED):

    rng = random.Random(seed)

    experiments = []

    sequence = 0

    for block in range(1, 6):

        profiles = list(PROFILES)

        rng.shuffle(profiles)

        for position, cpu_limit in enumerate(
            profiles, start=1
        ):

            sequence += 1

            experiments.append({
                "experiment_id": f"C{sequence:02d}",
                "sequence": sequence,
                "block": block,
                "position_in_block": position,
                "execution_profile": PROFILES[cpu_limit],
                "cpu_request_millicores": 250,
                "cpu_limit_millicores": cpu_limit,
                "memory_request_mib": 64,
                "memory_limit_mib": 128,
                "planned_duration_seconds": 120,
                "dataset_partition": (
                    "development"
                    if block <= 3
                    else "held_out"
                ),
            })

    return {
        "schema_version": 1,
        "campaign_id": CAMPAIGN_ID,
        "randomization_seed": seed,
        "benchmark_version": "foreground-v2",
        "experiment_count": len(experiments),
        "block_count": 5,
        "repetitions_per_profile": 5,
        "monitoring": {
            "scrape_interval_seconds": 2,
            "scrape_timeout_seconds": 2,
            "pre_registration_window_seconds": 180,
            "minimum_pre_registration_samples": 3,
        },
        "acceptance": {
            "minimum_coverage_percent": 95,
            "maximum_energy_sample_gap_seconds": 3,
            "counter_resets_allowed": 0,
            "extrapolation_allowed": False,
            "checksum_verification_required": True,
            "runtime_identity_consistency_required": True,
            "complete_evidence_required": True,
        },
        "safety": {
            "minimum_idle_observation_seconds": 180,
            "external_power_required": True,
            "power_profile": "balanced",
            "cpu_temperature_upper_bound_c": 80,
            "concurrent_experiments_allowed": False,
            "automatic_retries_allowed": False,
            "pause_on_failed_experiment": True,
            "execution_authorized": False,
        },
        "dataset_policy": {
            "historical_experiments_included": False,
            "rejected_measurements_included": False,
            "runtime_feature_leakage_allowed": False,
            "training_authorized": False,
            "model_qualified": False,
        },
        "experiments": experiments,
    }


def serialize(plan):

    return (
        json.dumps(
            plan,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        ) + "\n"
    ).encode("utf-8")


def write_plan(destination, plan):

    destination = Path(destination)

    payload = serialize(plan)

    destination.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    if destination.exists():

        if destination.is_symlink():
            raise RuntimeError(
                "Symbolic-link destination refused"
            )

        if destination.read_bytes() != payload:
            raise RuntimeError(
                "Existing campaign plan differs. "
                "Refusing to overwrite."
            )

    else:

        with destination.open("xb") as output:
            output.write(payload)

    return hashlib.sha256(payload).hexdigest()


def main():

    parser = argparse.ArgumentParser(
        description=__doc__
    )

    parser.add_argument(
        "--output",
        type=Path,
        default=Path(
            "evidence/campaign-v1/plan.json"
        ),
    )

    args = parser.parse_args()

    plan = build_plan()

    digest = write_plan(args.output, plan)

    print("Campaign:", plan["campaign_id"])
    print("Seed:", plan["randomization_seed"])

    for experiment in plan["experiments"]:

        print(
            experiment["experiment_id"],
            "| Block", experiment["block"],
            "| CPU", experiment["cpu_limit_millicores"],
            "|", experiment["dataset_partition"],
        )

    print("Planned experiments:", plan["experiment_count"])
    print("Plan SHA256:", digest)
    print("Plan location:", args.output)
    print("Execution authorized: False")
    print("Workloads submitted: 0")
    print("CAMPAIGN PLAN CREATED")


if __name__ == "__main__":
    main()
