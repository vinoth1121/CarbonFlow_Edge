
"""
CarbonFlow-Edge Energy Measurement API.

Features:
- Verified energy collection.
- Idempotent measurement reuse.
- Read-only energy retrieval.
- Workload-level measurement history.
- Pagination.
- Decimal-safe serialization.
- UTC timestamps.
- Controlled HTTP error responses.
"""

import logging

from datetime import timezone
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query

from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException

from requests.exceptions import RequestException

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.database import SessionLocal

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun
from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.schemas.energy import (
    EnergyCollectionResponse,
    EnergyMeasurementResponse,
    WorkloadEnergyListResponse,
)

from backend.app.services.energy_persistence import (
    EnergyPersistenceError,
    collect_run_energy,
    find_existing_measurement,
)


logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/energy",
    tags=["Energy Measurements"],
)


# ==================================================
# 1. RESPONSE SERIALIZATION
# ==================================================

def decimal_string(value):
    """Preserve decimal values without float conversion."""

    number = Decimal(str(value))

    if number == 0:
        return "0"

    result = format(number, "f")

    if "." in result:
        result = result.rstrip("0").rstrip(".")

    return result


def utc_timestamp(value):
    """Convert stored UTC timestamps into aware timestamps."""

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def serialize_measurement(measurement):
    """Convert a stored measurement into an API response."""

    return EnergyMeasurementResponse(
        measurement_id=measurement.id,
        workload_run_id=measurement.workload_run_id,

        pod_uid=measurement.pod_uid,
        pod_name=measurement.pod_name,
        namespace=measurement.namespace,
        node_name=measurement.node_name,

        source=measurement.source,
        measurement_method=measurement.measurement_method,
        energy_scope=measurement.energy_scope,
        energy_zone=measurement.energy_zone,

        observed_energy_joules=decimal_string(
            measurement.observed_energy_joules
        ),

        observed_average_power_watts=decimal_string(
            measurement.observed_average_power_watts
        ),

        first_counter_joules=decimal_string(
            measurement.first_counter_joules
        ),

        last_counter_joules=decimal_string(
            measurement.last_counter_joules
        ),

        execution_duration_seconds=decimal_string(
            measurement.execution_duration_seconds
        ),

        observed_duration_seconds=decimal_string(
            measurement.observed_duration_seconds
        ),

        coverage_percent=decimal_string(
            measurement.coverage_percent
        ),

        largest_sample_gap_seconds=decimal_string(
            measurement.largest_sample_gap_seconds
        ),

        unobserved_start_seconds=decimal_string(
            measurement.unobserved_start_seconds
        ),

        unobserved_end_seconds=decimal_string(
            measurement.unobserved_end_seconds
        ),

        sample_count=measurement.sample_count,

        extrapolated=measurement.extrapolated,

        started_at=utc_timestamp(
            measurement.started_at
        ),

        finished_at=utc_timestamp(
            measurement.finished_at
        ),

        created_at=utc_timestamp(
            measurement.created_at
        ),
    )


def database_unavailable():
    return HTTPException(
        status_code=503,
        detail="Energy measurement database unavailable.",
    )


# ==================================================
# 2. COLLECT OR REUSE ENERGY
# ==================================================

@router.post(
    "/runs/{run_id}/collect",
    response_model=EnergyCollectionResponse,
    status_code=200,
    summary="Collect verified workload energy",
    responses={
        404: {"description": "Workload run not found"},
        409: {"description": "Measurement conflict"},
        503: {"description": "Required service unavailable"},
    },
)
def collect_energy(run_id: UUID):

    run_id_string = str(run_id)

    try:
        # Confirm that the execution exists.
        with SessionLocal() as db:

            run = db.get(
                WorkloadRun,
                run_id_string,
            )

            if run is None:
                raise HTTPException(
                    status_code=404,
                    detail="Workload run not found.",
                )

        # Reuse the verified Milestone 5.10 service.
        return collect_run_energy(run_id_string)

    except EnergyPersistenceError as exc:

        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except SQLAlchemyError as exc:

        logger.exception(
            "Energy collection database failure."
        )

        raise database_unavailable() from exc

    except (
        ApiException,
        ConfigException,
        RequestException,
        RuntimeError,
        OSError,
        LookupError,
    ) as exc:

        logger.exception(
            "Energy collection dependency failure."
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Unable to collect verified energy "
                "from the execution environment."
            ),
        ) from exc


# ==================================================
# 3. RETRIEVE ENERGY FOR ONE EXECUTION
# ==================================================

@router.get(
    "/runs/{run_id}",
    response_model=EnergyMeasurementResponse,
    summary="Retrieve stored workload energy",
    responses={
        404: {"description": "Run or measurement not found"},
        409: {"description": "Conflicting measurements"},
        503: {"description": "Database unavailable"},
    },
)
def get_run_energy(run_id: UUID):

    run_id_string = str(run_id)

    try:
        with SessionLocal() as db:

            run = db.get(
                WorkloadRun,
                run_id_string,
            )

            if run is None:
                raise HTTPException(
                    status_code=404,
                    detail="Workload run not found.",
                )

            measurement = find_existing_measurement(
                db,
                run_id_string,
            )

            if measurement is None:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        "No stored energy measurement "
                        "exists for this run."
                    ),
                )

            return serialize_measurement(
                measurement
            )

    except EnergyPersistenceError as exc:

        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except SQLAlchemyError as exc:

        logger.exception(
            "Energy retrieval database failure."
        )

        raise database_unavailable() from exc


# ==================================================
# 4. LIST ENERGY MEASUREMENTS FOR A WORKLOAD
# ==================================================

@router.get(
    "/workloads/{workload_id}",
    response_model=WorkloadEnergyListResponse,
    summary="List workload energy measurement history",
    responses={
        404: {"description": "Workload not found"},
        503: {"description": "Database unavailable"},
    },
)
def get_workload_energy(
    workload_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):

    workload_id_string = str(workload_id)

    try:
        with SessionLocal() as db:

            workload = db.get(
                Workload,
                workload_id_string,
            )

            if workload is None:
                raise HTTPException(
                    status_code=404,
                    detail="Workload not found.",
                )

            count_statement = (
                select(func.count())
                .select_from(WorkloadEnergyMeasurement)
                .join(
                    WorkloadRun,
                    WorkloadEnergyMeasurement.workload_run_id
                    == WorkloadRun.id,
                )
                .where(
                    WorkloadRun.workload_id
                    == workload_id_string
                )
            )

            total = db.scalar(count_statement) or 0

            statement = (
                select(WorkloadEnergyMeasurement)
                .join(
                    WorkloadRun,
                    WorkloadEnergyMeasurement.workload_run_id
                    == WorkloadRun.id,
                )
                .where(
                    WorkloadRun.workload_id
                    == workload_id_string
                )
                .order_by(
                    WorkloadEnergyMeasurement.created_at.desc(),
                    WorkloadEnergyMeasurement.id.desc(),
                )
                .limit(limit)
                .offset(offset)
            )

            measurements = db.scalars(
                statement
            ).all()

            return WorkloadEnergyListResponse(
                workload_id=workload_id_string,
                total=total,
                limit=limit,
                offset=offset,
                measurements=[
                    serialize_measurement(measurement)
                    for measurement in measurements
                ],
            )

    except SQLAlchemyError as exc:

        logger.exception(
            "Workload energy history database failure."
        )

        raise database_unavailable() from exc
