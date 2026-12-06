"""Read-only scheduling scenario API."""

import logging

from typing import Annotated, Literal

from fastapi import APIRouter, Query, HTTPException

from backend.app.api.routes.research_energy import (
    verified_advice,
)

from backend.app.services.research_scheduler import (
    evaluate_scenario,
)


router = APIRouter(
    prefix="/research",
    tags=["Research Scheduling"],
)

logger = logging.getLogger(__name__)


@router.get("/scheduling-scenario")
def scheduling_scenario(

    cpu_limit_millicores: Annotated[int, Query()],

    current_intensity: Annotated[
        float, Query(ge=0, le=5000)
    ],

    future_intensity: Annotated[
        float, Query(ge=0, le=5000)
    ],

    delay_seconds: Annotated[
        int, Query(ge=1, le=86400)
    ] = 3600,

    deadline_seconds: Annotated[
        int, Query(ge=1, le=86400)
    ] = 7200,

    allow_delay: bool = True,

    criticality: Literal[
        "critical", "flexible"
    ] = "flexible",

    node_ready: bool = True,

    available_cpu_millicores: Annotated[
        int, Query(ge=0, le=100000)
    ] = 1000,

    available_memory_mib: Annotated[
        int, Query(ge=0, le=1000000)
    ] = 128,

):

    if cpu_limit_millicores not in (250, 500, 1000):

        raise HTTPException(
            status_code=422,
            detail="Unsupported CPU profile.",
        )

    try:

        advice = verified_advice(
            cpu_limit_millicores,
            None,
        )

        return evaluate_scenario(
            advice=advice,
            cpu_limit=cpu_limit_millicores,
            current_intensity=current_intensity,
            future_intensity=future_intensity,
            delay_seconds=delay_seconds,
            deadline_seconds=deadline_seconds,
            allow_delay=allow_delay,
            criticality=criticality,
            node_ready=node_ready,
            available_cpu_millicores=available_cpu_millicores,
            available_memory_mib=available_memory_mib,
        )

    except Exception as exc:

        logger.exception(
            "Research scheduling scenario unavailable"
        )

        raise HTTPException(
            status_code=503,
            detail="Verified scheduling scenario unavailable.",
        ) from exc
