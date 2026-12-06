"""
CarbonFlow-Edge Workload Status Synchronization.

Synchronizes Kubernetes Job state with:
1. workloads
2. workload_runs

Both database tables are updated in one transaction.
"""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select

from backend.app.core.database import SessionLocal
from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun
from backend.app.services.kubernetes_jobs import get_smoke_job_status


STATUS_MAPPING = {
    "pending": "queued",
    "running": "running",
    "succeeded": "succeeded",
    "failed": "failed",
}

TERMINAL_STATES = {
    "succeeded",
    "failed",
    "cancelled",
}

STATUS_ORDER = {
    "unknown": 0,
    "submitted": 0,
    "queued": 1,
    "running": 2,
    "succeeded": 3,
    "failed": 3,
}


def utc_naive(value):
    """
    Convert a timezone-aware Kubernetes datetime
    into a timezone-naive UTC datetime for MySQL.
    """

    if value is None:
        return None

    if value.tzinfo is None:
        raise ValueError(
            "Expected timezone-aware Kubernetes timestamp."
        )

    return value.astimezone(
        timezone.utc
    ).replace(tzinfo=None)


def can_advance(current_status, new_status):
    """
    Prevent backward transitions and changes
    to completed execution states.
    """

    if current_status in TERMINAL_STATES:
        return False

    return (
        STATUS_ORDER[new_status]
        >= STATUS_ORDER[current_status]
    )



def sync_workload_status(workload_id: str) -> dict:
    """
    Synchronize the latest workload execution attempt.

    Safety rules:
    - Select the latest execution attempt from MySQL.
    - Lock workload and execution records.
    - Verify Kubernetes Job name, namespace and UID.
    - Prevent backward status transitions.
    - Preserve terminal execution states.
    - Never recreate missing Kubernetes Jobs.
    """

    normalized_id = str(UUID(workload_id))

    with SessionLocal() as db:

        # 1. Lock the workload.
        workload = db.get(
            Workload,
            normalized_id,
            with_for_update=True,
        )

        if workload is None:
            raise ValueError(
                "Workload not found in MySQL."
            )

        previous_status = workload.status

        # 2. Retrieve and lock the latest execution attempt.
        statement = (
            select(WorkloadRun)
            .where(
                WorkloadRun.workload_id == normalized_id
            )
            .order_by(WorkloadRun.attempt.desc())
            .limit(1)
            .with_for_update()
        )

        run = db.scalars(statement).first()

        if run is None:
            raise RuntimeError(
                "Workload has no execution record."
            )

        if not run.kubernetes_uid:
            raise RuntimeError(
                "Execution reservation is not finalized."
            )

        # 3. Read the correct Kubernetes execution attempt.
        result = get_smoke_job_status(
            normalized_id,
            attempt=run.attempt,
        )

        kubernetes_status = result["status"]

        # 4. Verify the expected Job identity.
        if run.job_name != result["job_name"]:
            raise RuntimeError(
                "Kubernetes Job name mismatch."
            )

        if run.namespace != result["namespace"]:
            raise RuntimeError(
                "Kubernetes namespace mismatch."
            )

        # Missing Jobs must not be marked as failed.
        if kubernetes_status == "not_found":
            return {
                "workload_id": normalized_id,
                "attempt": run.attempt,
                "previous_status": previous_status,
                "current_status": previous_status,
                "kubernetes_status": kubernetes_status,
                "history_status": run.status,
                "updated": False,
                "reason": "Kubernetes Job not found",
            }

        if run.kubernetes_uid != result["kubernetes_uid"]:
            raise RuntimeError(
                "Kubernetes Job UID mismatch."
            )

        new_status = STATUS_MAPPING[kubernetes_status]

        # 5. Protect completed executions.
        if (
            workload.status in TERMINAL_STATES
            or run.status in TERMINAL_STATES
        ):

            if not (
                workload.status == run.status == new_status
            ):
                raise RuntimeError(
                    "Terminal execution state conflict."
                )

            return {
                "workload_id": normalized_id,
                "attempt": run.attempt,
                "previous_status": previous_status,
                "current_status": workload.status,
                "kubernetes_status": kubernetes_status,
                "history_status": run.status,
                "updated": False,
            }

        workload_updated = False
        history_updated = False

        # 6. Advance workload status.
        if can_advance(workload.status, new_status):

            if workload.status != new_status:
                workload.status = new_status
                workload_updated = True

        # 7. Advance latest execution status.
        if can_advance(run.status, new_status):

            if run.status != new_status:
                run.status = new_status
                history_updated = True

        # 8. Record execution timestamps.
        started_at = utc_naive(
            result.get("started_at")
        )

        if (
            started_at is not None
            and run.started_at is None
        ):
            run.started_at = started_at
            history_updated = True

        finished_at = utc_naive(
            result.get("finished_at")
        )

        if (
            finished_at is not None
            and run.finished_at is None
        ):
            run.finished_at = finished_at
            history_updated = True

        # 9. Capture failure information.
        if new_status == "failed":

            failure_reason = (
                result.get("failure_reason")
                or "Kubernetes Job failed without a reported reason."
            )

            failure_reason = str(failure_reason)[:500]

            if run.failure_reason != failure_reason:
                run.failure_reason = failure_reason
                history_updated = True

        # 10. Store the observation timestamp.
        run.last_observed_at = datetime.now(
            timezone.utc
        ).replace(tzinfo=None)

        # Capture the response before committing.
        response = {
            "workload_id": normalized_id,
            "attempt": run.attempt,
            "previous_status": previous_status,
            "current_status": workload.status,
            "kubernetes_status": kubernetes_status,
            "history_status": run.status,
            "updated": workload_updated or history_updated,
        }

        # 11. Commit workload and execution history together.
        db.commit()

        return response
