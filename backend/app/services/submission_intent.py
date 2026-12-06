"""
CarbonFlow-Edge durable workload submission intent.

Reserves execution attempts in MySQL before
Kubernetes Job creation.

Supports predefined smoke-test and immutable
foreground V2 benchmark resource profiles.

Preserves execution identity, submission recovery,
retry safety, and historical execution records.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.services.kubernetes_jobs import (
    NAMESPACE,
    build_profile_job,
    build_job_name,
    SMOKE_PROFILE,
    ENERGY_BENCHMARK_PROFILE,
)

from backend.app.services.benchmark_resource_profiles import (
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
    get_benchmark_resource_profile,
)


# --------------------------------------------------
# Supported workload registration profiles
# --------------------------------------------------

def _benchmark_registration(profile_id: str, name: str) -> dict:
    """Derive registration requirements from the resource registry."""

    resource = get_benchmark_resource_profile(profile_id)

    return {
        "name": name,
        "cpu": resource.cpu_request_millicores,
        "memory": resource.memory_request_mib,
        "criticality": "flexible",
    }


WORKLOAD_PROFILES = {
    SMOKE_PROFILE: {
        "name": "CarbonFlow Smoke Test",
        "cpu": 100,
        "memory": 64,
        "criticality": "flexible",
    },

    ENERGY_BENCHMARK_PROFILE: _benchmark_registration(
        ENERGY_BENCHMARK_PROFILE,
        "CarbonFlow Energy Benchmark",
    ),

    CPU250_ENERGY_PROFILE: _benchmark_registration(
        CPU250_ENERGY_PROFILE,
        "CarbonFlow Energy Benchmark CPU250",
    ),

    CPU1000_ENERGY_PROFILE: _benchmark_registration(
        CPU1000_ENERGY_PROFILE,
        "CarbonFlow Energy Benchmark CPU1000",
    ),
}


# --------------------------------------------------
# Submission exceptions
# --------------------------------------------------

class SubmissionIntentConflict(Exception):
    """The workload cannot safely reserve an execution."""


def _require_supported_profile(profile: str) -> dict:

    if (
        type(profile) is not str
        or profile not in WORKLOAD_PROFILES
    ):
        raise SubmissionIntentConflict(
            "Unsupported workload execution profile."
        )

    return WORKLOAD_PROFILES[profile]


# --------------------------------------------------
# 1. Reserve a durable execution
# --------------------------------------------------

def reserve_smoke_intent(
    db: Session,
    workload_id: str,
    *,
    profile: str = SMOKE_PROFILE,
) -> dict:
    """
    Create or reuse a durable first-attempt reservation.

    Supports smoke-test and registered energy benchmark
    execution profiles.

    The Workload row is locked to serialize reservations.

    No Kubernetes API request is made here.
    """

    try:

        # 1. Validate workload identity.

        normalized_id = str(UUID(workload_id))

        # 2. Validate the immutable execution profile.

        expected = _require_supported_profile(profile)

        # 3. Generate the deterministic Job name.

        job_name = build_profile_job(
            normalized_id,
            profile=profile,
        )["metadata"]["name"]

        # 4. Lock the workload record.

        workload = db.get(
            Workload,
            normalized_id,
            with_for_update=True,
        )

        if workload is None:
            raise LookupError("Workload not found.")

        # 5. Validate workload status.

        if workload.status != "submitted":
            raise SubmissionIntentConflict(
                "Only submitted workloads can reserve execution."
            )

        # 6. Validate workload registration configuration.

        if (
            workload.name != expected["name"]
            or workload.criticality != expected["criticality"]
            or workload.cpu_millicores != expected["cpu"]
            or workload.memory_mib != expected["memory"]
            or workload.allow_delay
        ):
            raise SubmissionIntentConflict(
                "Workload does not match the requested profile."
            )

        # 7. Retrieve the first execution reservation.

        statement = (
            select(WorkloadRun)
            .where(
                WorkloadRun.workload_id == normalized_id,
                WorkloadRun.attempt == 1,
            )
            .with_for_update()
        )

        existing = db.scalars(statement).first()

        reused = existing is not None

        # 8. Create a new durable reservation.

        if existing is None:

            db.add(
                WorkloadRun(
                    workload_id=normalized_id,
                    attempt=1,
                    execution_profile=profile,
                    namespace=NAMESPACE,
                    job_name=job_name,
                    kubernetes_uid=None,
                    status="unknown",
                )
            )

        # 9. Reject inconsistent existing reservations.

        elif (
            existing.status != "unknown"
            or existing.namespace != NAMESPACE
            or existing.job_name != job_name
            or existing.kubernetes_uid is not None
            or existing.execution_profile != profile
        ):
            raise SubmissionIntentConflict(
                "Existing execution record conflicts "
                "with the expected reservation."
            )

        # 10. Commit before contacting Kubernetes.

        db.commit()

        return {
            "workload_id": normalized_id,
            "attempt": 1,
            "job_name": job_name,
            "namespace": NAMESPACE,
            "reused_intent": reused,
        }

    except Exception:

        db.rollback()
        raise


# --------------------------------------------------
# 2. Finalize a durable execution
# --------------------------------------------------

def finalize_smoke_intent(
    db: Session,
    workload_id: str,
    job_result: dict,
    *,
    attempt: int = 1,
    profile: str = SMOKE_PROFILE,
) -> dict:
    """
    Finalize the latest durable execution reservation.

    Supports multiple execution attempts while
    preserving previous execution history.

    Safety rules:
    - Validate the execution profile.
    - Verify Kubernetes Job identity.
    - Lock workload and latest execution record.
    - Reject stale execution attempts.
    - Prevent execution profile mismatches.
    - Advance unknown -> queued atomically.
    - Preserve running and terminal execution states.
    """

    try:

        # 1. Validate workload identity.

        normalized_id = str(UUID(workload_id))

        # 2. Validate the execution profile.

        _require_supported_profile(profile)

        # 3. Generate the expected Job name.

        expected_job_name = build_job_name(
            normalized_id,
            attempt,
        )

        job_uid = job_result.get("kubernetes_uid")

        # 4. Verify Kubernetes Job identity.

        if (
            job_result.get("job_name") != expected_job_name
            or job_result.get("namespace") != NAMESPACE
            or not isinstance(job_uid, str)
            or not job_uid
            or len(job_uid) > 36
        ):
            raise SubmissionIntentConflict(
                "Kubernetes Job identity is invalid."
            )

        # 5. Lock the workload.

        workload = db.get(
            Workload,
            normalized_id,
            with_for_update=True,
        )

        if workload is None:
            raise LookupError("Workload not found.")

        # 6. Retrieve the latest execution attempt.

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
            raise SubmissionIntentConflict(
                "Execution reservation is missing."
            )

        # 7. Reject outdated execution attempts.

        if run.attempt != attempt:
            raise SubmissionIntentConflict(
                "Requested attempt is not the latest "
                "execution attempt."
            )

        # 8. Verify execution identity and profile.

        if (
            run.namespace != NAMESPACE
            or run.job_name != expected_job_name
            or run.kubernetes_uid not in (None, job_uid)
            or run.execution_profile != profile
        ):
            raise SubmissionIntentConflict(
                "Execution reservation identity mismatch."
            )

        # 9. Finalize a newly reserved attempt.

        if run.status == "unknown":

            if workload.status != "submitted":
                raise SubmissionIntentConflict(
                    "Workload state conflicts with reservation."
                )

            run.kubernetes_uid = job_uid

            run.status = "queued"

            workload.status = "queued"

            db.commit()

            return {
                "workload_id": normalized_id,
                "attempt": attempt,
                "job_name": expected_job_name,
                "kubernetes_uid": job_uid,
                "status": "queued",
                "already_finalized": False,
            }

        # 10. Preserve previously finalized executions.

        allowed_states = {
            "queued",
            "running",
            "succeeded",
            "failed",
            "cancelled",
        }

        if (
            run.status in allowed_states
            and workload.status == run.status
            and run.kubernetes_uid == job_uid
        ):

            current_status = run.status

            db.rollback()

            return {
                "workload_id": normalized_id,
                "attempt": attempt,
                "job_name": expected_job_name,
                "kubernetes_uid": job_uid,
                "status": current_status,
                "already_finalized": True,
            }

        # 11. Reject inconsistent execution states.

        raise SubmissionIntentConflict(
            "Execution status is inconsistent."
        )

    except Exception:

        db.rollback()
        raise
