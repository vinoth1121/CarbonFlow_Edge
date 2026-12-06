"""Read-only results from the completed fixed-work campaign."""

import logging
import math

from statistics import mean
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query


router = APIRouter(
    prefix="/research",
    tags=["Research Results"],
)

logger = logging.getLogger(__name__)


def load_verified_results():

    from tools import fixed_work_remaining as runner

    root = runner.ROOT

    plan_path = root / "plan.json"

    runner.require(
        runner.digest(plan_path) == runner.PLAN_HASH,
        "Invalid fixed-work plan",
    )

    plan = runner.load(plan_path)

    runner.require(
        runner.cc.inspect_campaign(runner.ORIGINAL) is None,
        "Original campaign integrity failure",
    )

    summary_path = root / "campaign-summary.json"

    summary_hash = runner.digest(summary_path)

    manifest = (
        root / "campaign-summary.sha256"
    ).read_text().strip()

    runner.require(
        manifest == f"{summary_hash}  campaign-summary.json",
        "Campaign summary checksum mismatch",
    )

    summary = runner.load(summary_path)

    records = []
    identities = []

    for slot in plan["experiments"]:

        result, identity = runner.verify_accepted(slot)

        records.append(result)
        identities.append(identity)

    runner.require(
        len(records) == 6
        and len({
            x["job_uid"] for x in identities
        }) == 6
        and len({
            x["pod_uid"] for x in identities
        }) == 6,
        "Invalid experimental identities",
    )

    runner.require(
        records == summary["records"],
        "Campaign record mismatch",
    )

    runner.require(
        summary["plan_sha256"] == runner.PLAN_HASH
        and summary["runtime_baseline_sha256"]
        == runner.digest(root / "runtime-baseline.json")
        and summary["accepted_experiments"] == 6
        and summary["actual_equal_work_executed"] is True
        and summary["production_qualified"] is False
        and summary["actual_carbon_savings_measured"] is False
        and summary["whole_device_energy_measured"] is False,
        "Invalid campaign provenance or scope",
    )

    groups = {
        cpu: [
            record for record in records
            if record["cpu_limit_millicores"] == cpu
        ]
        for cpu in (500, 1000)
    }

    runner.require(
        all(len(group) == 3 for group in groups.values()),
        "Invalid profile distribution",
    )

    energies = {
        cpu: mean(
            float(item["observed_energy_joules"])
            for item in items
        )
        for cpu, items in groups.items()
    }

    runtimes = {
        cpu: mean(
            float(item["elapsed_seconds"])
            for item in items
        )
        for cpu, items in groups.items()
    }

    reduction = (
        100 * (energies[1000] - energies[500])
        / energies[1000]
    )

    calculated = {
        "cpu500_mean_observed_energy_joules":
            energies[500],
        "cpu1000_mean_observed_energy_joules":
            energies[1000],
        "cpu500_mean_runtime_seconds":
            runtimes[500],
        "cpu1000_mean_runtime_seconds":
            runtimes[1000],
        "observed_energy_reduction_percent":
            reduction,
    }

    for key, value in calculated.items():

        runner.require(
            math.isclose(
                float(summary[key]),
                value,
                rel_tol=1e-12,
                abs_tol=1e-12,
            ),
            "Summary calculation mismatch: " + key,
        )

    return {
        **summary,
        **calculated,
        "status": "verified_fixed_work_research",
        "energy_difference_joules":
            energies[1000] - energies[500],
        "runtime_ratio_cpu500_to_cpu1000":
            runtimes[500] / runtimes[1000],
        "evidence_verified": True,
        "summary_sha256": summary_hash,
        "execution_authorized": False,
        "database_modified": False,
        "workload_submitted": False,
    }


def carbon_scenario(
    results,
    current_intensity,
    future_intensity,
):

    for intensity in (
        current_intensity,
        future_intensity,
    ):

        if not (
            math.isfinite(intensity)
            and 0 <= intensity <= 5000
        ):

            raise ValueError("Invalid carbon intensity")

    conventional = (
        results["cpu1000_mean_observed_energy_joules"]
        * current_intensity / 3_600_000
    )

    energy_aware = (
        results["cpu500_mean_observed_energy_joules"]
        * current_intensity / 3_600_000
    )

    carbon_aware = (
        results["cpu500_mean_observed_energy_joules"]
        * future_intensity / 3_600_000
    )

    reduction = (
        100 * (conventional - carbon_aware)
        / conventional
        if conventional > 0 else None
    )

    return {
        "current_intensity_gco2_per_kwh":
            current_intensity,
        "future_intensity_gco2_per_kwh":
            future_intensity,
        "conventional_estimated_carbon_grams":
            conventional,
        "energy_aware_estimated_carbon_grams":
            energy_aware,
        "future_cpu500_estimated_carbon_grams":
            carbon_aware,
        "estimated_carbon_reduction_percent":
            reduction,
        "carbon_intensity_source":
            "caller_supplied_scenario",
        "live_carbon_data": False,
        "actual_carbon_savings_measured": False,
        "deadline_feasibility_verified": False,
    }


@router.get("/fixed-work-results")
def fixed_work_results(

    current_intensity: Annotated[
        float | None, Query(ge=0, le=5000)
    ] = None,

    future_intensity: Annotated[
        float | None, Query(ge=0, le=5000)
    ] = None,

):

    if (
        (current_intensity is None)
        != (future_intensity is None)
    ):

        raise HTTPException(
            status_code=422,
            detail="Supply both scenario intensities or neither.",
        )

    try:

        results = load_verified_results()

        if current_intensity is not None:

            results["carbon_scenario"] = carbon_scenario(
                results,
                current_intensity,
                future_intensity,
            )

        return results

    except Exception as error:

        logger.exception("Research evidence unavailable")

        raise HTTPException(
            status_code=503,
            detail="Verified research results unavailable.",
        ) from error
