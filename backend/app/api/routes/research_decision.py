"""Read-only empirical fixed-work scheduling recommendations."""

import math
import logging

from pathlib import Path
from statistics import mean

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

from backend.app.api.routes.research_results import (
    load_verified_results,
)


router = APIRouter(
    prefix="/research",
    tags=["Scheduling Intelligence"],
)

logger = logging.getLogger(__name__)

WORK_ITERATIONS = 200_000_000

PLANNING_ALLOWANCE_SECONDS = 10


def recommend(
    records,
    deadline_seconds,
    current_intensity,
    future_intensity,
    delay_seconds,
    allow_delay,
):

    limits = (
        (deadline_seconds, 1, 86400),
        (current_intensity, 0, 5000),
        (future_intensity, 0, 5000),
        (delay_seconds, 0, 86400),
    )

    for value, minimum, maximum in limits:

        if not (
            math.isfinite(value)
            and minimum <= value <= maximum
        ):

            raise ValueError("Invalid scenario parameter")

    if len(records) != 6:

        raise ValueError("Six verified experiments required")

    if len({
        record["experiment_id"]
        for record in records
    }) != 6:

        raise ValueError("Duplicate experiment identity")

    for record in records:

        if (
            record["accepted"] is not True
            or record["iterations"] != WORK_ITERATIONS
            or record["checksum"] != 16315
            or record["extrapolated"] is not False
            or record["energy_scope"]
            != "attributed_cpu_package"
            or record["cpu_limit_millicores"]
            not in (500, 1000)
        ):

            raise ValueError("Invalid research evidence")

        for field in (
            "elapsed_seconds",
            "observed_energy_joules",
        ):

            value = record[field]

            if not math.isfinite(value) or value <= 0:

                raise ValueError("Invalid observation")

    profiles = []

    for cpu in (500, 1000):

        group = [
            record for record in records
            if record["cpu_limit_millicores"] == cpu
        ]

        if len(group) != 3:

            raise ValueError(
                "Three observations per profile required"
            )

        profiles.append({
            "cpu_limit_millicores": cpu,
            "observations": len(group),
            "mean_observed_energy_joules": mean(
                row["observed_energy_joules"]
                for row in group
            ),
            "mean_computation_seconds": mean(
                row["elapsed_seconds"]
                for row in group
            ),
            "maximum_observed_computation_seconds": max(
                row["elapsed_seconds"]
                for row in group
            ),
        })

    candidates = []

    for profile in profiles:

        timings = [
            ("immediate", 0, current_intensity)
        ]

        if allow_delay and delay_seconds > 0:

            timings.append(
                ("delayed", delay_seconds, future_intensity)
            )

        for timing, wait, intensity in timings:

            finish = (
                wait
                + profile[
                    "maximum_observed_computation_seconds"
                ]
                + PLANNING_ALLOWANCE_SECONDS
            )

            margin = deadline_seconds - finish

            feasible = margin >= 0

            carbon = (
                profile["mean_observed_energy_joules"]
                * intensity / 3_600_000
            )

            candidates.append({
                **profile,
                "timing": timing,
                "delay_seconds": wait,
                "carbon_intensity_gco2_per_kwh":
                    intensity,
                "planning_completion_seconds": finish,
                "deadline_margin_seconds": margin,
                "scenario_feasible": feasible,
                "estimated_carbon_grams": carbon,
                "reason": (
                    "Fits empirical planning deadline"
                    if feasible
                    else "Exceeds empirical planning deadline"
                ),
            })

    immediate = [
        candidate for candidate in candidates
        if candidate["scenario_feasible"]
        and candidate["timing"] == "immediate"
    ]

    eligible = [
        candidate for candidate in candidates
        if candidate["scenario_feasible"]
    ]

    conventional = min(
        immediate,
        key=lambda candidate: (
            candidate["planning_completion_seconds"],
            candidate["cpu_limit_millicores"],
        ),
        default=None,
    )

    energy_aware = min(
        immediate,
        key=lambda candidate: (
            candidate["mean_observed_energy_joules"],
            candidate["planning_completion_seconds"],
        ),
        default=None,
    )

    carbon_aware = min(
        eligible,
        key=lambda candidate: (
            candidate["estimated_carbon_grams"],
            candidate["planning_completion_seconds"],
            candidate["delay_seconds"],
        ),
        default=None,
    )

    estimated_reduction = None

    if (
        conventional is not None
        and carbon_aware is not None
        and conventional["estimated_carbon_grams"] > 0
    ):

        estimated_reduction = 100 * (
            1
            - carbon_aware["estimated_carbon_grams"]
            / conventional["estimated_carbon_grams"]
        )

    return {
        "status": (
            "scenario_recommendation_available"
            if carbon_aware is not None
            else "no_feasible_candidate"
        ),
        "work_iterations": WORK_ITERATIONS,
        "deadline_seconds": deadline_seconds,
        "current_intensity": current_intensity,
        "future_intensity": future_intensity,
        "allow_delay": allow_delay,
        "planning_allowance_seconds":
            PLANNING_ALLOWANCE_SECONDS,
        "conventional": conventional,
        "energy_aware": energy_aware,
        "carbon_aware": carbon_aware,
        "estimated_carbon_reduction_percent":
            estimated_reduction,
        "candidates": candidates,
        "energy_scope": "attributed_cpu_package",
        "deadline_guaranteed": False,
        "live_node_availability_verified": False,
        "live_carbon_data": False,
        "actual_carbon_savings_measured": False,
        "execution_authorized": False,
        "production_qualified": False,
        "limitations": [
            "Single-machine fixed-work research",
            "Three observations per CPU profile",
            "Maximum observed computation runtime is not a bound",
            "Ten-second allowance is a planning assumption",
            "Carbon intensity is caller supplied",
            "No actual workload is scheduled",
        ],
    }


@router.get("/decision")
def decision(
    deadline_seconds: float = Query(
        300, ge=1, le=86400
    ),
    current_intensity: float = Query(
        675, ge=0, le=5000
    ),
    future_intensity: float = Query(
        350, ge=0, le=5000
    ),
    delay_seconds: float = Query(
        60, ge=0, le=86400
    ),
    allow_delay: bool = True,
    include_cncie_readiness: bool = False,
):

    try:

        evidence = load_verified_results()

        result = recommend(
            evidence["records"],
            deadline_seconds,
            current_intensity,
            future_intensity,
            delay_seconds,
            allow_delay,
        )

        if include_cncie_readiness:
            from backend.app.services.cncie_live_status import live_status
            from backend.app.services.when_scheduler import cncie_when_readiness

            result["cncie_when_readiness"] = (
                cncie_when_readiness(live_status())
            )

        return {
            **result,
            "evidence_verified": True,
            "summary_sha256":
                evidence["summary_sha256"],
            "historical_execution_node":
                "asus-tuf-gaming-f16",
            "database_modified": False,
            "workload_submitted": False,
        }

    except Exception as error:

        logger.exception(
            "Research recommendation unavailable"
        )

        raise HTTPException(
            status_code=503,
            detail="Verified recommendation unavailable.",
        ) from error


@router.get(
    "/scheduler",
    response_class=HTMLResponse,
)
def scheduler_dashboard():

    path = Path(__file__).with_suffix(".html")

    return HTMLResponse(
        path.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )
