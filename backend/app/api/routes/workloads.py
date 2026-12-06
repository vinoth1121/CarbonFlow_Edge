
"""
CarbonFlow-Edge workload management API.

Features:
- Workload registration.
- Workload retrieval and pagination.
- Durable Kubernetes execution.
- Predefined execution profiles.
- Safe smoke-test retries.
- Execution history.
"""

import logging
import os

from datetime import timezone
from uuid import UUID

from kubernetes.client.rest import ApiException

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    status,
)

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.database import get_db

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.schemas.workload import (
    WorkloadCreate,
    WorkloadRead,
)

from backend.app.schemas.workload_run import (
    WorkloadRunRead,
)

from backend.app.services.kubernetes_jobs import (
    submit_smoke_job,
    read_existing_smoke_job,
    SMOKE_PROFILE,
    ENERGY_BENCHMARK_PROFILE,
)

from backend.app.services.submission_intent import (
    SubmissionIntentConflict,
    reserve_smoke_intent,
    finalize_smoke_intent,
)

from backend.app.services.benchmark_resource_profiles import (
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)

from backend.app.services.retry_intent import (
    reserve_smoke_retry,
)


# ==================================================
# CONFIGURATION
# ==================================================

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/workloads",
    tags=["Workloads"],
)


# ==================================================
# 1. CREATE WORKLOAD
# POST /api/v1/workloads
# ==================================================

@router.post(
    "",
    response_model=WorkloadRead,
    status_code=status.HTTP_201_CREATED,
)
def create_workload(
    payload: WorkloadCreate,
    db: Session = Depends(get_db),
):
    """
    Register a workload in MySQL.

    This endpoint does not execute Kubernetes Jobs.
    """

    deadline = None

    if payload.deadline_at is not None:

        deadline = (
            payload.deadline_at
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )

    workload = Workload(
        name=payload.name,
        criticality=payload.criticality,
        status="submitted",
        cpu_millicores=payload.cpu_millicores,
        memory_mib=payload.memory_mib,
        allow_delay=payload.allow_delay,
        deadline_at=deadline,
    )

    try:

        db.add(workload)

        db.commit()

        db.refresh(workload)

        logger.info(
            "Workload created successfully: %s",
            workload.id,
        )

        return workload

    except SQLAlchemyError:

        db.rollback()

        logger.exception(
            "Failed to create workload"
        )

        raise HTTPException(
            status_code=500,
            detail="Unable to save workload.",
        )


# ==================================================
# 2. LIST WORKLOADS
# GET /api/v1/workloads
# ==================================================

@router.get(
    "",
    response_model=list[WorkloadRead],
    status_code=status.HTTP_200_OK,
)
def list_workloads(
    limit: int = Query(
        default=20,
        ge=1,
        le=100,
    ),
    offset: int = Query(
        default=0,
        ge=0,
    ),
    db: Session = Depends(get_db),
):
    """Retrieve paginated workload records."""

    try:

        statement = (
            select(Workload)
            .order_by(
                Workload.created_at.desc(),
                Workload.id.desc(),
            )
            .offset(offset)
            .limit(limit)
        )

        workloads = db.scalars(statement).all()

        return workloads

    except SQLAlchemyError:

        logger.exception(
            "Failed to retrieve workloads"
        )

        raise HTTPException(
            status_code=500,
            detail="Unable to retrieve workloads.",
        )


# ==================================================
# 3. GET WORKLOAD BY ID
# GET /api/v1/workloads/{workload_id}
# ==================================================

@router.get(
    "/{workload_id}",
    response_model=WorkloadRead,
    status_code=status.HTTP_200_OK,
)
def get_workload(
    workload_id: UUID,
    db: Session = Depends(get_db),
):
    """Retrieve a specific workload."""

    try:

        workload = db.get(
            Workload,
            str(workload_id),
        )

    except SQLAlchemyError:

        logger.exception(
            "Failed to retrieve workload: %s",
            workload_id,
        )

        raise HTTPException(
            status_code=500,
            detail="Unable to retrieve workload.",
        )

    if workload is None:

        raise HTTPException(
            status_code=404,
            detail="Workload not found",
        )

    return workload


# ==================================================
# 4. RETRY FAILED SMOKE WORKLOAD
# POST /api/v1/workloads/{workload_id}/retry
# ==================================================

@router.post(
    "/{workload_id}/retry",
    status_code=202,
)
def retry_workload(
    workload_id: str,
    db: Session = Depends(get_db),
):
    """
    Retry an eligible failed smoke-test workload.

    Benchmark retries are not enabled yet.
    """

    # 1. Validate workload identity.

    try:

        normalized_id = str(
            UUID(str(workload_id))
        )

    except (ValueError, TypeError):

        raise HTTPException(
            status_code=422,
            detail="Invalid workload ID.",
        )

    # 2. Reserve or reuse the retry attempt.

    try:

        intent = reserve_smoke_retry(
            db,
            normalized_id,
        )

    except LookupError:

        raise HTTPException(
            status_code=404,
            detail="Workload not found.",
        )

    except SubmissionIntentConflict as error:

        raise HTTPException(
            status_code=409,
            detail=str(error),
        )

    except SQLAlchemyError:

        raise HTTPException(
            status_code=500,
            detail="Unable to reserve retry execution.",
        )

    attempt = intent["attempt"]

    # 3. Submit or recover the Job.

    try:

        if intent["reused_intent"]:

            job_result = read_existing_smoke_job(
                normalized_id,
                attempt=attempt,
            )

        else:

            job_result = submit_smoke_job(
                normalized_id,
                attempt=attempt,
                dry_run=False,
            )

    except ApiException as error:

        if (
            intent["reused_intent"]
            and error.status == 404
        ):

            raise HTTPException(
                status_code=409,
                detail=(
                    "An unfinished retry reservation exists, "
                    "but its Kubernetes Job was not found. "
                    "Manual reconciliation is required."
                ),
            )

        raise HTTPException(
            status_code=502,
            detail=(
                "Kubernetes retry submission or recovery "
                "failed. The reservation has been retained."
            ),
        )

    except ValueError:

        raise HTTPException(
            status_code=409,
            detail="Kubernetes Job identity conflict.",
        )

    except Exception:

        raise HTTPException(
            status_code=502,
            detail=(
                "Unable to complete Kubernetes retry request. "
                "The reservation has been retained."
            ),
        )

    # 4. Finalize the corresponding attempt.

    try:

        result = finalize_smoke_intent(
            db,
            normalized_id,
            job_result,
            attempt=attempt,
        )

    except LookupError:

        raise HTTPException(
            status_code=404,
            detail="Workload not found.",
        )

    except SubmissionIntentConflict as error:

        raise HTTPException(
            status_code=409,
            detail=str(error),
        )

    except SQLAlchemyError:

        raise HTTPException(
            status_code=500,
            detail=(
                "Retry Job exists, but finalization failed. "
                "Automatic recovery may complete the request."
            ),
        )

    # 5. Return execution details.

    return {
        "workload_id": normalized_id,
        "attempt": attempt,
        "job_name": result["job_name"],
        "namespace": intent["namespace"],
        "kubernetes_uid": result["kubernetes_uid"],
        "status": result["status"],
        "submitted": True,
        "reused_intent": intent["reused_intent"],
        "recovered_existing": job_result.get(
            "recovered_existing",
            False,
        ),
        "already_finalized": result["already_finalized"],
        "message": "Retry execution recorded.",
    }


# ==================================================
# 5. EXECUTE SMOKE TEST
# POST /api/v1/workloads/{workload_id}/run-smoke
# ==================================================

@router.post(
    "/{workload_id}/run-smoke",
    status_code=status.HTTP_202_ACCEPTED,
)
def run_smoke_workload(
    workload_id: UUID,
    db: Session = Depends(get_db),
):
    """Execute a registered smoke-test workload."""

    return run_profile_workload(
        workload_id,
        db,
        profile=SMOKE_PROFILE,
    )


# ==================================================
# 6. EXECUTE ENERGY BENCHMARK
# POST /api/v1/workloads/{workload_id}/run-energy-benchmark
# ==================================================

@router.post(
    "/{workload_id}/run-energy-benchmark",
    status_code=status.HTTP_202_ACCEPTED,
)
def run_energy_benchmark(
    workload_id: UUID,
    db: Session = Depends(get_db),
):
    """Execute a registered energy benchmark."""

    return run_profile_workload(
        workload_id,
        db,
        profile=ENERGY_BENCHMARK_PROFILE,
    )


# ==================================================
# 7. SHARED WORKLOAD EXECUTION ENGINE
# ==================================================

def _run_experimental_benchmark(
    workload_id: UUID,
    db: Session,
    *,
    profile: str,
):
    """Explicitly gated manual experimental execution."""

    if profile not in (
        CPU250_ENERGY_PROFILE,
        CPU1000_ENERGY_PROFILE,
    ):
        raise HTTPException(
            status_code=422,
            detail="Unsupported experimental profile.",
        )

    if os.getenv(
        "CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS",
        "0",
    ) != "1":

        raise HTTPException(
            status_code=503,
            detail=(
                "Experimental benchmark execution is disabled."
            ),
        )

    return run_profile_workload(
        workload_id,
        db,
        profile=profile,
    )


@router.post(
    "/{workload_id}/run-energy-benchmark-cpu250",
    status_code=status.HTTP_202_ACCEPTED,
)
def run_energy_benchmark_cpu250(
    workload_id: UUID,
    db: Session = Depends(get_db),
):
    """Execute the predefined 250m CPU benchmark."""

    return _run_experimental_benchmark(
        workload_id,
        db,
        profile=CPU250_ENERGY_PROFILE,
    )


@router.post(
    "/{workload_id}/run-energy-benchmark-cpu1000",
    status_code=status.HTTP_202_ACCEPTED,
)
def run_energy_benchmark_cpu1000(
    workload_id: UUID,
    db: Session = Depends(get_db),
):
    """Execute the predefined 1000m CPU benchmark."""

    return _run_experimental_benchmark(
        workload_id,
        db,
        profile=CPU1000_ENERGY_PROFILE,
    )


def run_profile_workload(
    workload_id: UUID,
    db: Session,
    *,
    profile: str,
):
    """
    Shared durable submission workflow.

    Reserve -> Submit or recover -> Finalize.

    Never recreate a missing Job for an old reservation.
    """

    normalized_id = str(workload_id)

    profile_args = (
        {}
        if profile == SMOKE_PROFILE
        else {"profile": profile}
    )

    # 1. Reserve execution in MySQL.

    try:

        intent = reserve_smoke_intent(
            db,
            normalized_id,
            **profile_args,
        )

    except LookupError:

        raise HTTPException(
            status_code=404,
            detail="Workload not found.",
        )

    except SubmissionIntentConflict as error:

        raise HTTPException(
            status_code=409,
            detail=str(error),
        )

    except SQLAlchemyError:

        logger.exception(
            "Execution reservation failed"
        )

        raise HTTPException(
            status_code=500,
            detail="Unable to reserve workload execution.",
        )

    # 2. Submit or recover the correct Job.

    try:

        if intent["reused_intent"]:

            result = read_existing_smoke_job(
                normalized_id,
                **profile_args,
            )

        else:

            result = submit_smoke_job(
                normalized_id,
                dry_run=False,
                **profile_args,
            )

    except ApiException as error:

        if (
            intent["reused_intent"]
            and error.status == 404
        ):

            raise HTTPException(
                status_code=409,
                detail=(
                    "The reserved Kubernetes Job was not found. "
                    "It may still be pending creation or may "
                    "have been deleted. Manual reconciliation "
                    "is required; no duplicate was created."
                ),
            )

        logger.exception(
            "Kubernetes submission or recovery failed"
        )

        raise HTTPException(
            status_code=502,
            detail="Kubernetes submission or recovery failed.",
        )

    except ValueError:

        logger.warning(
            "Existing Kubernetes Job failed validation"
        )

        raise HTTPException(
            status_code=409,
            detail="Existing Kubernetes Job identity mismatch.",
        )

    except Exception:

        logger.exception(
            "Unexpected Kubernetes operation failure"
        )

        raise HTTPException(
            status_code=502,
            detail="Unable to process Kubernetes Job.",
        )

    # 3. Finalize execution history.

    try:

        finalized = finalize_smoke_intent(
            db,
            normalized_id,
            result,
            **profile_args,
        )

    except SubmissionIntentConflict:

        logger.exception(
            "Execution finalization conflict"
        )

        raise HTTPException(
            status_code=409,
            detail="Execution reservation state conflict.",
        )

    except LookupError:

        raise HTTPException(
            status_code=404,
            detail="Reserved workload not found.",
        )

    except SQLAlchemyError:

        logger.exception(
            "Execution finalization failed"
        )

        raise HTTPException(
            status_code=500,
            detail=(
                "Kubernetes Job exists, but MySQL finalization "
                "failed. The reservation is retained for recovery."
            ),
        )

    # 4. Return execution details.

    return {
        "workload_id": normalized_id,
        "job_name": result["job_name"],
        "namespace": result["namespace"],
        "status": finalized["status"],
        "submitted": True,
        "reused_intent": intent["reused_intent"],
        "recovered_existing": result.get(
            "recovered_existing",
            False,
        ),
        "already_finalized": finalized[
            "already_finalized"
        ],
        "message": (
            "Smoke-test execution recorded."
            if profile == SMOKE_PROFILE
            else "Energy benchmark execution recorded."
        ),
    }


# ==================================================
# 8. WORKLOAD EXECUTION HISTORY
# GET /api/v1/workloads/{workload_id}/runs
# ==================================================

@router.get(
    "/{workload_id}/runs",
    response_model=list[WorkloadRunRead],
    status_code=status.HTTP_200_OK,
)
def list_workload_runs(
    workload_id: UUID,
    limit: int = Query(
        default=20,
        ge=1,
        le=100,
    ),
    offset: int = Query(
        default=0,
        ge=0,
    ),
    db: Session = Depends(get_db),
):
    """Retrieve saved Kubernetes execution history."""

    normalized_id = str(workload_id)

    try:

        # 1. Verify the workload exists.

        workload = db.get(
            Workload,
            normalized_id,
        )

        if workload is None:

            raise HTTPException(
                status_code=404,
                detail="Workload not found",
            )

        # 2. Retrieve execution records.

        statement = (
            select(WorkloadRun)
            .where(
                WorkloadRun.workload_id == normalized_id
            )
            .order_by(
                WorkloadRun.attempt.desc()
            )
            .offset(offset)
            .limit(limit)
        )

        runs = db.scalars(statement).all()

        return runs

    except SQLAlchemyError:

        logger.exception(
            "Failed to retrieve execution history"
        )

        raise HTTPException(
            status_code=500,
            detail="Unable to retrieve execution history.",
        )
