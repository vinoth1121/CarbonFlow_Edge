
"""
CarbonFlow-Edge durable retry reservation service.

Preserves previous execution history and reserves
a new attempt for an eligible failed smoke test.

This service does not create Kubernetes Jobs.
"""

from datetime import datetime, timezone, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.services.kubernetes_jobs import (
    NAMESPACE,
    build_job_name,
)

from backend.app.services.submission_intent import (
    SubmissionIntentConflict,
)


MAX_ATTEMPTS = 3
RETRY_COOLDOWN_SECONDS = 30


def reserve_smoke_retry(
    db: Session,
    workload_id: str,
) -> dict:
    """
    Reserve or reuse a durable retry attempt.

    Safety rules:
    - Only predefined smoke-test workloads.
    - Only previously failed executions.
    - Maximum three total attempts.
    - Minimum cooldown after failure.
    - Preserve previous execution records.
    - Never contact Kubernetes directly.
    """

    normalized_id = str(UUID(workload_id))

    try:
        # 1. Lock the workload.
        workload = db.get(
            Workload,
            normalized_id,
            with_for_update=True,
        )

        if workload is None:
            raise LookupError("Workload not found.")

        # 2. Validate the supported workload profile.
        if (
            workload.name != "CarbonFlow Smoke Test"
            or workload.criticality != "flexible"
            or workload.cpu_millicores != 100
            or workload.memory_mib != 64
            or workload.allow_delay
        ):
            raise SubmissionIntentConflict(
                "Workload is not eligible for smoke-test retry."
            )

        # 3. Retrieve the latest execution attempt.
        statement = (
            select(WorkloadRun)
            .where(
                WorkloadRun.workload_id == normalized_id
            )
            .order_by(WorkloadRun.attempt.desc())
            .limit(1)
            .with_for_update()
        )

        latest = db.scalars(statement).first()

        if latest is None:
            raise SubmissionIntentConflict(
                "No previous execution exists."
            )

        # Reject retries for every non-smoke profile.

        if latest.execution_profile != "smoke":

            raise SubmissionIntentConflict(
                "Only smoke-test executions can be retried."
            )

        # 4. Verify the latest execution identity.
        expected_name = build_job_name(
            normalized_id,
            latest.attempt,
        )

        if (
            latest.namespace != NAMESPACE
            or latest.job_name != expected_name
        ):
            raise SubmissionIntentConflict(
                "Previous execution identity mismatch."
            )

        # 5. Reuse an existing unfinished retry.
        if (
            workload.status == "submitted"
            and latest.status == "unknown"
            and latest.kubernetes_uid is None
            and 2 <= latest.attempt <= MAX_ATTEMPTS
        ):
            response = {
                "workload_id": normalized_id,
                "attempt": latest.attempt,
                "job_name": latest.job_name,
                "namespace": NAMESPACE,
                "reused_intent": True,
            }

            db.commit()
            return response

        # 6. Require a confirmed failed execution.
        if (
            workload.status != "failed"
            or latest.status != "failed"
            or not latest.kubernetes_uid
        ):
            raise SubmissionIntentConflict(
                "Only confirmed failed executions can be retried."
            )

        # 7. Enforce maximum attempts.
        if latest.attempt >= MAX_ATTEMPTS:
            raise SubmissionIntentConflict(
                "Maximum execution attempts reached."
            )

        now = datetime.now(
            timezone.utc
        ).replace(tzinfo=None)

        # 8. Enforce retry cooldown.
        failure_times = [
            value
            for value in (
                latest.finished_at,
                latest.last_observed_at,
            )
            if value is not None
        ]

        if not failure_times:
            raise SubmissionIntentConflict(
                "Failure timestamp unavailable."
            )

        failed_at = max(failure_times)

        retry_after = failed_at + timedelta(
            seconds=RETRY_COOLDOWN_SECONDS
        )

        if now < retry_after:
            raise SubmissionIntentConflict(
                "Retry cooldown has not elapsed."
            )

        # 9. Respect the workload deadline.
        if (
            workload.deadline_at is not None
            and workload.deadline_at <= now
        ):
            raise SubmissionIntentConflict(
                "Workload deadline has expired."
            )

        # 10. Reserve the next execution attempt.
        next_attempt = latest.attempt + 1

        next_job_name = build_job_name(
            normalized_id,
            next_attempt,
        )

        retry_run = WorkloadRun(
            workload_id=normalized_id,
            attempt=next_attempt,
            namespace=NAMESPACE,
            job_name=next_job_name,
            kubernetes_uid=None,
            status="unknown",
        )

        db.add(retry_run)

        workload.status = "submitted"

        # 11. Persist the retry reservation.
        db.commit()

        return {
            "workload_id": normalized_id,
            "attempt": next_attempt,
            "job_name": next_job_name,
            "namespace": NAMESPACE,
            "reused_intent": False,
        }

    except Exception:
        db.rollback()
        raise
