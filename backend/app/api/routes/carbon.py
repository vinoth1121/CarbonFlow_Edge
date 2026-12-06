
"""
CarbonFlow-Edge carbon estimation API.

Milestone 5.12.3

Features:
- Read-only workload carbon estimation.
- Explicit caller-supplied carbon intensity.
- UUID and decimal input validation.
- Typed API responses.
- Measurement provenance preservation.
- Controlled HTTP error responses.
- No automatic energy extrapolation.
- No workload creation or database writes.
"""

import logging

from dataclasses import asdict
from decimal import Decimal
from uuid import UUID

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
)

from sqlalchemy.exc import SQLAlchemyError

from backend.app.schemas.carbon import (
    WorkloadCarbonResponse,
)

from backend.app.services.carbon_emissions import (
    CarbonCalculationError,
)

from backend.app.services.workload_carbon import (
    WorkloadCarbonError,
    WorkloadCarbonNotFound,
    estimate_run_carbon,
)


logger = logging.getLogger(__name__)


MAX_SCENARIO_INTENSITY = Decimal("10000")


router = APIRouter(
    prefix="/carbon",
    tags=["Carbon Emissions"],
)


# ==================================================
# 1. WORKLOAD CARBON ESTIMATION
# ==================================================

@router.get(
    "/runs/{run_id}/estimate",
    response_model=WorkloadCarbonResponse,
    summary="Estimate workload carbon emissions",
    description=(
        "Calculate estimated operational carbon "
        "emissions from an existing verified energy "
        "measurement using caller-supplied hypothetical "
        "carbon intensity. No live grid intensity "
        "is retrieved and no energy is extrapolated."
    ),
    responses={
        404: {
            "description": (
                "Workload run or energy measurement "
                "not found"
            )
        },
        409: {
            "description": (
                "Ineligible workload or invalid "
                "stored energy measurement"
            )
        },
        503: {
            "description": "Database unavailable"
        },
    },
)
def get_run_carbon_estimate(

    run_id: UUID,

    carbon_intensity_gco2e_per_kwh: str = Query(
        ...,

        min_length=1,

        max_length=12,

        pattern=r"^[0-9]{1,5}(\.[0-9]{1,6})?$",

        description=(
            "Hypothetical electricity carbon intensity "
            "in gCO2e/kWh. Accepted range: 0 to 10000, "
            "with up to six decimal places."
        ),

        examples=["500"],
    ),
):

    # Step 1: Validate the supplied scenario.

    intensity = Decimal(
        carbon_intensity_gco2e_per_kwh
    )

    if not (
        Decimal("0")
        <= intensity
        <= MAX_SCENARIO_INTENSITY
    ):

        raise HTTPException(
            status_code=422,

            detail=(
                "Carbon intensity must be between "
                "0 and 10000 gCO2e/kWh."
            ),
        )

    # Step 2: Estimate emissions from stored energy.

    try:

        result = estimate_run_carbon(

            workload_run_id=str(run_id),

            carbon_intensity_gco2e_per_kwh=(
                intensity
            ),
        )

        # Step 3: Return the typed response.

        return WorkloadCarbonResponse(
            **asdict(result)
        )

    except WorkloadCarbonNotFound as exc:

        raise HTTPException(

            status_code=404,

            detail=str(exc),

        ) from exc

    except WorkloadCarbonError as exc:

        raise HTTPException(

            status_code=409,

            detail=str(exc),

        ) from exc

    except CarbonCalculationError as exc:

        logger.warning(
            "Carbon calculation rejected for run %s",
            run_id,
        )

        raise HTTPException(

            status_code=409,

            detail=(
                "Stored energy cannot be used "
                "for carbon estimation."
            ),

        ) from exc

    except SQLAlchemyError as exc:

        logger.exception(
            "Carbon estimation database failure."
        )

        raise HTTPException(

            status_code=503,

            detail=(
                "Carbon estimation database unavailable."
            ),

        ) from exc
