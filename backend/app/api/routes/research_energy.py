"""Read-only research energy prediction endpoints."""

import logging

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query


router = APIRouter(
    prefix="/research",
    tags=["Research Energy Advisory"],
)

logger = logging.getLogger(__name__)

PROFILES = {
    250: "energy-benchmark-cpu250",
    500: "energy-benchmark",
    1000: "energy-benchmark-cpu1000",
}


def verified_advice(cpu_limit, carbon_intensity):

    # Evidence is local to this research repository.
    # Refuse inference from an unexpected working directory.
    project = Path(__file__).resolve().parents[4]

    if Path.cwd().resolve() != project:
        raise RuntimeError("Unexpected research repository")

    from tools import campaign_advisory as advisory

    artifact, evaluation, provenance = (
        advisory.load_verified_model()
    )

    result = advisory.build_advice(
        artifact,
        evaluation,
        cpu_limit,
        carbon_intensity,
    )

    return {
        **result,
        "execution_profile": PROFILES[cpu_limit],
        "research_evaluation_verified": True,
        "model_provenance": provenance,
        "overall_evaluation_metrics":
            evaluation["overall_metrics"],
        "database_modified": False,
        "workload_submitted": False,
        "execution_authorized": False,
        "production_qualified": False,
    }


@router.get("/energy-advisory")
def get_research_energy_advisory(

    cpu_limit_millicores: Annotated[
        int,
        Query(description="Supported CPU limit: 250, 500 or 1000"),
    ],

    cpu_request_millicores: Annotated[
        int,
        Query(ge=250, le=250),
    ] = 250,

    memory_limit_mib: Annotated[
        int,
        Query(ge=128, le=128),
    ] = 128,

    duration_seconds: Annotated[
        int,
        Query(ge=120, le=120),
    ] = 120,

    carbon_intensity_gco2_per_kwh: Annotated[
        float | None,
        Query(
            ge=0,
            le=5000,
            description=(
                "Caller-supplied scenario carbon "
                "intensity; not live grid data"
            ),
        ),
    ] = None,

):

    if cpu_limit_millicores not in PROFILES:

        raise HTTPException(
            status_code=422,
            detail="Supported CPU limits are 250, 500 and 1000.",
        )

    try:

        return verified_advice(
            cpu_limit_millicores,
            carbon_intensity_gco2_per_kwh,
        )

    except Exception as exc:

        logger.exception(
            "Research energy advisory verification failed"
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Verified research energy advisory "
                "is unavailable."
            ),
        ) from exc
