"""Work-normalized energy and carbon research simulation."""

import argparse
import csv
import math
import tempfile

from collections import Counter
from pathlib import Path
from statistics import median, mean, stdev

from tools import campaign_controller as cc
from tools import campaign_train as ml
from tools import campaign_advisory as advisory


ROOT = Path("evidence/campaign-v1")

PROFILES = (250, 500, 1000)


def require(condition, message):

    if not condition:
        raise ValueError(message)


def load_records():

    require(
        cc.inspect_campaign(ROOT) is None,
        "Campaign incomplete",
    )

    plan = cc.load(ROOT / "plan.json")

    records = []

    for slot in plan["experiments"]:

        directory = (
            ROOT / "runs" / slot["experiment_id"]
        )

        quality = cc.validate_completed(
            directory,
            slot,
        )

        computation = cc.load(
            directory / "computation.json"
        )

        raw = cc.load(
            directory / "raw-energy-recalculation.json"
        )

        cc.validate_energy(raw)

        require(
            len(quality["checks"]) == 30
            and all(quality["checks"].values()),
            "Scientific quality verification failed",
        )

        iterations = int(quality["iterations"])

        throughput = float(
            quality["iterations_per_second"]
        )

        energy = float(
            raw["observed_energy_joules"]
        )

        observed_duration = float(
            raw["observed_duration_seconds"]
        )

        require(
            iterations == computation["iterations"],
            "Computation evidence mismatch",
        )

        require(
            energy == float(
                quality["observed_energy_joules"]
            ),
            "Energy evidence mismatch",
        )

        require(
            iterations > 0
            and math.isfinite(throughput)
            and throughput > 0
            and math.isfinite(energy)
            and energy > 0,
            "Invalid benchmark measurements",
        )

        require(
            114 <= observed_duration <= 122,
            "Invalid observed energy duration",
        )

        records.append({
            "experiment_id": slot["experiment_id"],
            "partition": slot["dataset_partition"],
            "block": slot["block"],
            "cpu_limit_millicores":
                slot["cpu_limit_millicores"],
            "iterations": iterations,
            "iterations_per_second": throughput,
            "observed_energy_joules": energy,
            "observed_duration_seconds":
                observed_duration,
            "coverage_percent":
                float(quality["coverage_percent"]),
            "observed_joules_per_million_iterations":
                energy * 1_000_000 / iterations,
            "measurement_id": quality["measurement_id"],
        })

    require(len(records) == 15, "Incorrect campaign size")

    require(
        len({
            row["measurement_id"] for row in records
        }) == 15,
        "Duplicate energy measurements",
    )

    require(
        Counter(
            row["partition"] for row in records
        ) == {
            "development": 9,
            "held_out": 6,
        },
        "Unexpected dataset partitions",
    )

    return records


def summarize(records, partition):

    result = {}

    for cpu in PROFILES:

        selected = [
            row
            for row in records
            if row["partition"] == partition
            and row["cpu_limit_millicores"] == cpu
        ]

        expected = (
            3 if partition == "development" else 2
        )

        require(
            len(selected) == expected,
            "Incorrect profile distribution",
        )

        ratios = [
            row["observed_joules_per_million_iterations"]
            for row in selected
        ]

        rates = [
            row["iterations_per_second"]
            for row in selected
        ]

        result[str(cpu)] = {
            "observations": len(selected),
            "median_joules_per_million_iterations":
                median(ratios),
            "mean_joules_per_million_iterations":
                mean(ratios),
            "standard_deviation": stdev(ratios),
            "median_iterations_per_second":
                median(rates),
            "minimum_joules_per_million_iterations":
                min(ratios),
            "maximum_joules_per_million_iterations":
                max(ratios),
        }

    return result


def scenario(
    development,
    target_iterations,
    current_intensity,
    future_intensity,
    delay_seconds,
    deadline_seconds,
    allow_delay=True,
):

    require(
        type(target_iterations) is int
        and target_iterations > 0,
        "Invalid target iterations",
    )

    require(
        delay_seconds > 0
        and deadline_seconds > 0,
        "Invalid scheduling times",
    )

    for intensity in (
        current_intensity, future_intensity
    ):

        require(
            math.isfinite(intensity)
            and 0 <= intensity <= 5000,
            "Invalid scenario intensity",
        )

    candidates = []

    for cpu in PROFILES:

        profile = development[str(cpu)]

        duration = (
            target_iterations
            / profile["median_iterations_per_second"]
        )

        energy = (
            target_iterations / 1_000_000
            * profile[
                "median_joules_per_million_iterations"
            ]
        )

        for kind, delay, intensity in (
            ("immediate", 0, current_intensity),
            ("delayed", delay_seconds, future_intensity),
        ):

            eligible = (
                duration <= 120
                and delay + duration <= deadline_seconds
                and (kind == "immediate" or allow_delay)
            )

            candidates.append({
                "cpu_limit_millicores": cpu,
                "execution_window": kind,
                "delay_seconds": delay,
                "estimated_runtime_seconds": duration,
                "estimated_completion_seconds":
                    delay + duration,
                "estimated_energy_proxy_joules": energy,
                "scenario_carbon_intensity": intensity,
                "estimated_carbon_grams":
                    advisory.estimate_carbon(
                        energy, intensity
                    ),
                "eligible": eligible,
            })

    immediate = [
        row
        for row in candidates
        if row["eligible"]
        and row["execution_window"] == "immediate"
    ]

    feasible = [
        row
        for row in candidates
        if row["eligible"]
    ]

    require(
        bool(immediate),
        "No eligible immediate execution option",
    )

    conventional = min(
        immediate,
        key=lambda row: (
            row["estimated_completion_seconds"]
        ),
    )

    energy_aware = min(
        immediate,
        key=lambda row: (
            row["estimated_energy_proxy_joules"]
        ),
    )

    carbon_aware = min(
        feasible,
        key=lambda row: (
            row["estimated_carbon_grams"],
            row["estimated_completion_seconds"],
        ),
    )

    def reduction(before, after):

        if before == 0:
            return None

        return 100 * (before - after) / before

    # Avoid delaying for negligible scenario improvements.
    delay_gain = reduction(
        energy_aware["estimated_carbon_grams"],
        carbon_aware["estimated_carbon_grams"],
    )

    if (
        carbon_aware["execution_window"] == "delayed"
        and (delay_gain is None or delay_gain < 5)
    ):

        carbon_aware = energy_aware

    return {
        "target_iterations": target_iterations,
        "current_intensity": current_intensity,
        "future_intensity": future_intensity,
        "deadline_seconds": deadline_seconds,
        "delay_allowed": allow_delay,
        "candidates": candidates,
        "conventional": conventional,
        "energy_aware": energy_aware,
        "carbon_aware": carbon_aware,
        "estimated_energy_reduction_percent":
            reduction(
                conventional[
                    "estimated_energy_proxy_joules"
                ],
                energy_aware[
                    "estimated_energy_proxy_joules"
                ],
            ),
        "estimated_carbon_reduction_percent":
            reduction(
                conventional[
                    "estimated_carbon_grams"
                ],
                carbon_aware[
                    "estimated_carbon_grams"
                ],
            ),
        "equal_work_execution_measured": False,
        "live_carbon_forecast": False,
        "production_qualified": False,
        "execution_authorized": False,
        "energy_scope": "attributed_cpu_package",
        "result_type": "work_normalized_simulation",
    }


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--target-iterations",
        type=int,
        default=30_000_000,
    )

    parser.add_argument(
        "--current-intensity",
        type=float,
        default=675,
    )

    parser.add_argument(
        "--future-intensity",
        type=float,
        default=350,
    )

    args = parser.parse_args()

    destination = ROOT / "efficiency-v1"

    require(
        not destination.exists(),
        "Efficiency archive already exists",
    )

    artifact, evaluation, provenance = (
        advisory.load_verified_model()
    )

    records = load_records()

    development = summarize(
        records, "development"
    )

    held_out = summarize(
        records, "held_out"
    )

    settings = {
        "development": development,
        "target_iterations": args.target_iterations,
        "current_intensity": args.current_intensity,
        "future_intensity": args.future_intensity,
        "delay_seconds": 3600,
        "deadline_seconds": 7200,
    }

    comparison = scenario(**settings)

    # Verify deadline and delay-permission safeguards.
    immediate_only = scenario(
        **settings,
        allow_delay=False,
    )

    require(
        immediate_only["carbon_aware"][
            "execution_window"
        ] == "immediate",
        "Delay permission violation",
    )

    short_deadline = scenario(
        **{
            **settings,
            "deadline_seconds": 120,
        }
    )

    require(
        short_deadline["carbon_aware"][
            "execution_window"
        ] == "immediate",
        "Deadline violation",
    )

    for policy in (
        "conventional",
        "energy_aware",
        "carbon_aware",
    ):

        require(
            comparison[policy]["eligible"],
            "Ineligible policy selected",
        )

    print("\n===== DEVELOPMENT EFFICIENCY =====")

    for cpu, result in development.items():

        print(
            "CPU:", cpu,
            "| J/million iterations:",
            round(
                result[
                    "median_joules_per_million_iterations"
                ], 8
            ),
            "| Iterations/s:",
            round(
                result[
                    "median_iterations_per_second"
                ], 2
            ),
        )

    print("\n===== HELD-OUT DESCRIPTIVE COMPARISON =====")

    for cpu, result in held_out.items():

        print(
            "CPU:", cpu,
            "| J/million iterations:",
            round(
                result[
                    "median_joules_per_million_iterations"
                ], 8
            ),
        )

    print("\n===== SCHEDULING POLICY COMPARISON =====")

    for policy in (
        "conventional",
        "energy_aware",
        "carbon_aware",
    ):

        result = comparison[policy]

        print(
            policy,
            "| CPU:",
            result["cpu_limit_millicores"],
            "| Window:",
            result["execution_window"],
            "| Runtime:",
            round(
                result["estimated_runtime_seconds"],
                4,
            ),
            "s | Energy proxy:",
            round(
                result["estimated_energy_proxy_joules"],
                6,
            ),
            "J | Carbon:",
            round(
                result["estimated_carbon_grams"]
                * 1000,
                6,
            ),
            "mgCO2",
        )

    report = {
        "report_version": 1,
        "campaign_id": artifact["campaign_id"],
        "provenance": provenance,
        "development_statistics": development,
        "held_out_descriptive_statistics": held_out,
        "held_out_used_for_policy_selection": False,
        "comparison": comparison,
        "limitations": [
            "Observed energy divided by full-run iterations",
            "Partial energy measurement coverage",
            "Linear scaling to a target iteration count",
            "No actual equal-work benchmark executed",
            "Startup and idle energy not modeled",
            "Single physical machine",
            "Scenario carbon intensity, not live forecasts",
            "Attributed CPU-package energy only",
            "Not an independent validation of the new policy",
        ],
    }

    staging = Path(tempfile.mkdtemp(
        prefix=".efficiency-staging-",
        dir=ROOT,
    ))

    ml.write_json(
        staging / "efficiency-report.json",
        report,
    )

    with (staging / "observations.csv").open(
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
        not destination.exists(),
        "Archive already exists",
    )

    staging.rename(destination)

    print("\n===== FINAL SIMULATION RESULT =====")

    for name in (
        "estimated_energy_reduction_percent",
        "estimated_carbon_reduction_percent",
    ):

        print(name, ":", comparison[name])

    print("Observations verified: 15")
    print("Development policy statistics: 9")
    print("Held-out descriptive observations: 6")
    print("New workloads submitted: 0")
    print("Equal-work execution measured: False")
    print("Production authorization: False")
    print("Archive:", destination)
    print("WORK-NORMALIZED SIMULATION PASSED")


if __name__ == "__main__":
    main()
