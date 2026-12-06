
"""
CarbonFlow-Edge profile-aware automatic submission recovery.

Recovers existing Kubernetes Jobs associated with
the latest unfinished execution reservation.

Recovery never creates or deletes Kubernetes Jobs.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import aliased
from kubernetes.client.rest import ApiException

from backend.app.core.database import SessionLocal
from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.services.kubernetes_jobs import (
    read_existing_smoke_job,
    SMOKE_PROFILE,
)

from backend.app.services.submission_intent import (
    finalize_smoke_intent,
)

from backend.app.services.retry_intent import (
    MAX_ATTEMPTS,
)


# ==================================================
# 1. IDENTIFY UNFINISHED RESERVATIONS
# ==================================================

def unfinished_reservation_query(column):
    """
    Select only the latest unfinished execution
    attempt for each submitted workload.
    """

    newer_run = aliased(WorkloadRun)

    newer_attempt_exists = (
        select(1)
        .select_from(newer_run)
        .where(
            newer_run.workload_id == WorkloadRun.workload_id,
            newer_run.attempt > WorkloadRun.attempt,
        )
        .exists()
    )

    return (
        select(column)
        .join(
            Workload,
            Workload.id == WorkloadRun.workload_id,
        )
        .where(
            Workload.status == "submitted",
            WorkloadRun.status == "unknown",
            WorkloadRun.kubernetes_uid.is_(None),
            WorkloadRun.attempt.between(
                1,
                MAX_ATTEMPTS,
            ),
            ~newer_attempt_exists,
        )
    )


# ==================================================
# 2. RECOVER A RESERVED WORKLOAD
# ==================================================

def recover_reserved_workload(
    workload_id: str,
) -> dict:
    """
    Recover the latest unfinished execution attempt.

    Use the execution profile stored in MySQL.

    Never recreate a missing Kubernetes Job.
    """

    normalized_id = str(UUID(workload_id))

    # 1. Retrieve the durable attempt and profile.

    with SessionLocal() as db:

        statement = (
            unfinished_reservation_query(
                WorkloadRun.attempt
            )
            .add_columns(
                WorkloadRun.execution_profile
            )
            .where(
                WorkloadRun.workload_id == normalized_id
            )
        )

        reservation = db.execute(statement).first()

    if reservation is None:

        return {
            "workload_id": normalized_id,
            "recovered": False,
            "reason": "No unfinished reservation",
        }

    attempt, profile = reservation

    # Preserve existing smoke-test call compatibility.

    profile_args = (
        {}
        if profile == SMOKE_PROFILE
        else {"profile": profile}
    )

    # 2. Read and verify the correct Kubernetes Job.

    try:

        job_result = read_existing_smoke_job(
            normalized_id,
            attempt=attempt,
            **profile_args,
        )

    except ApiException as error:

        if error.status == 404:

            return {
                "workload_id": normalized_id,
                "attempt": attempt,
                "recovered": False,
                "reason": "Kubernetes Job not found",
            }

        raise

    # 3. Finalize the matching execution reservation.

    with SessionLocal() as db:

        result = finalize_smoke_intent(
            db,
            normalized_id,
            job_result,
            attempt=attempt,
            **profile_args,
        )

    return {
        "workload_id": normalized_id,
        "attempt": attempt,
        "recovered": True,
        "status": result["status"],
        "kubernetes_uid": result["kubernetes_uid"],
        "already_finalized": result["already_finalized"],
    }


# ==================================================
# 3. BATCH RECOVERY
# ==================================================

def recover_pending_reservations(
    after_id: str | None = None,
    limit: int = 10,
) -> str | None:
    """
    Recover a bounded batch of unfinished reservations.

    Cursor-based scanning prevents missing Jobs
    from blocking other recovery candidates.
    """

    if not 1 <= limit <= 25:
        raise ValueError(
            "Recovery limit must be between 1 and 25."
        )

    # 1. Retrieve pending workload identities.

    with SessionLocal() as db:

        statement = (
            unfinished_reservation_query(
                WorkloadRun.workload_id
            )
            .order_by(
                WorkloadRun.workload_id
            )
            .limit(limit)
        )

        if after_id is not None:

            statement = statement.where(
                WorkloadRun.workload_id > after_id
            )

        workload_ids = list(
            db.scalars(statement).all()
        )

    if not workload_ids:
        return None

    # 2. Recover each workload independently.

    for workload_id in workload_ids:

        try:

            result = recover_reserved_workload(
                workload_id
            )

            if result["recovered"]:

                print(
                    f"Recovery: {workload_id} | "
                    f"Attempt: {result.get('attempt')} | "
                    f"Status: {result['status']}",
                    flush=True,
                )

            else:

                print(
                    f"Recovery pending: {workload_id} | "
                    f"{result['reason']}",
                    flush=True,
                )

        except Exception as error:

            print(
                f"Recovery failed: {workload_id} | "
                f"{type(error).__name__}",
                flush=True,
            )

    # 3. Return the next recovery cursor.

    if len(workload_ids) == limit:
        return workload_ids[-1]

    return None
