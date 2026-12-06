
"""
CarbonFlow-Edge workload constraint adapter.

Milestone 5.14.7.4.1

Converts persisted SQLAlchemy workload records
into validated scheduling constraint snapshots.

Preserves original criticality and status.
Uses conservative scheduling for standard workloads.
Interprets database-naive timestamps as UTC.

No database writes or execution actions.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from backend.app.models.workload import Workload

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
    WorkloadConstraints,
    require_boolean,
    require_profiles,
    require_timestamp,
)


ADAPTER_POLICY = "database_workload_conservative_v1"


SUPPORTED_EXECUTION_PROFILES = frozenset({
    "smoke",
    "energy-benchmark",
})


VALID_WORKLOAD_STATUSES = frozenset({
    "submitted",
    "queued",
    "running",
    "succeeded",
    "failed",
    "cancelled",
})


CRITICALITY_MAPPING = {
    "critical": "critical",
    "standard": "critical",
    "flexible": "flexible",
}


# ==================================================
# 1. WORKLOAD CONSTRAINT SNAPSHOT
# ==================================================

@dataclass(frozen=True, slots=True)
class WorkloadConstraintSnapshot:

    adapter_policy: str

    original_criticality: str

    original_allow_delay: bool

    original_status: str

    constraints: WorkloadConstraints

    @property
    def effective_criticality(self) -> str:

        return self.constraints.criticality

    @property
    def effective_allow_delay(self) -> bool:

        return self.constraints.allow_delay

    @property
    def criticality_mapped(self) -> bool:

        return (
            self.original_criticality
            != self.effective_criticality
        )

    @property
    def delay_permission_restricted(self) -> bool:

        return (
            self.original_allow_delay
            and not self.effective_allow_delay
        )

    @property
    def execution_authorized(self) -> bool:

        return False


# ==================================================
# 2. VALIDATE WORKLOAD IDENTITY
# ==================================================

def validate_workload_id(value: str) -> str:

    if not isinstance(value, str):

        raise SchedulingConstraintError(
            "Workload ID must be a UUID string."
        )

    try:

        parsed = UUID(value)

    except ValueError as exc:

        raise SchedulingConstraintError(
            "Invalid workload UUID."
        ) from exc

    if str(parsed) != value:

        raise SchedulingConstraintError(
            "Workload UUID must use canonical format."
        )

    return value


# ==================================================
# 3. DATABASE UTC TIMESTAMP NORMALIZATION
# ==================================================

def normalize_database_deadline(
    value: datetime | None,
) -> datetime | None:

    """
    Database DateTime columns use naive UTC.

    Restore explicit UTC timezone information
    before passing timestamps to the scheduler.
    """

    if value is None:

        return None

    if not isinstance(value, datetime):

        raise SchedulingConstraintError(
            "Invalid database deadline timestamp."
        )

    if value.tzinfo is None:

        value = value.replace(
            tzinfo=timezone.utc
        )

    return require_timestamp(value)


# ==================================================
# 4. EXECUTION PROFILE VALIDATION
# ==================================================

def validate_execution_profiles(
    profiles,
) -> frozenset[str]:

    normalized = require_profiles(

        profiles,

        "Allowed execution profiles",
    )

    unsupported = (
        normalized - SUPPORTED_EXECUTION_PROFILES
    )

    if unsupported:

        raise SchedulingConstraintError(

            "Unsupported database execution profiles: "

            + ", ".join(sorted(unsupported))
        )

    return normalized


# ==================================================
# 5. DATABASE WORKLOAD ADAPTER
# ==================================================

def adapt_workload_constraints(
    workload: Workload,
    *,
    allowed_execution_profiles,
) -> WorkloadConstraintSnapshot:

    """
    Build a scheduling constraint snapshot.

    Profiles must be explicitly supplied by the caller.

    A recognized profile name does not establish
    hardware availability or equivalent workload output.

    Historical workloads may be evaluated for research,
    but no workload execution is authorized.
    """

    if not isinstance(workload, Workload):

        raise SchedulingConstraintError(
            "Invalid database workload record."
        )

    workload_id = validate_workload_id(
        workload.id
    )

    original_criticality = workload.criticality

    if (

        not isinstance(original_criticality, str)

        or original_criticality not in CRITICALITY_MAPPING
    ):

        raise SchedulingConstraintError(
            "Unsupported database workload criticality."
        )

    original_status = workload.status

    if (

        not isinstance(original_status, str)

        or original_status not in VALID_WORKLOAD_STATUSES
    ):

        raise SchedulingConstraintError(
            "Unsupported database workload status."
        )

    original_allow_delay = require_boolean(

        workload.allow_delay,

        "Database delay permission",
    )

    effective_criticality = (

        CRITICALITY_MAPPING[original_criticality]
    )

    effective_allow_delay = (

        original_allow_delay

        if effective_criticality == "flexible"

        else False
    )

    profiles = validate_execution_profiles(
        allowed_execution_profiles
    )

    deadline_at = normalize_database_deadline(
        workload.deadline_at
    )

    constraints = WorkloadConstraints(

        workload_id=workload_id,

        criticality=effective_criticality,

        cpu_millicores=workload.cpu_millicores,

        memory_mib=workload.memory_mib,

        allow_delay=effective_allow_delay,

        allowed_execution_profiles=profiles,

        deadline_at=deadline_at,
    )

    return WorkloadConstraintSnapshot(

        adapter_policy=ADAPTER_POLICY,

        original_criticality=original_criticality,

        original_allow_delay=original_allow_delay,

        original_status=original_status,

        constraints=constraints,
    )
