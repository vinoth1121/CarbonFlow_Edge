
"""
CarbonFlow-Edge workload scheduling constraints.

Milestone 5.14.1

Evaluates candidate execution feasibility before
carbon optimization.

No database writes, external requests, Kubernetes
actions or automatic scheduling are performed.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from backend.app.services.carbon_intensity import (
    CarbonIntensityError,
    normalize_timestamp,
)


class SchedulingConstraintError(ValueError):
    """Invalid scheduling input."""


# ==================================================
# 1. INPUT VALIDATION
# ==================================================

def require_text(value, field_name):

    if not isinstance(value, str) or not value.strip():

        raise SchedulingConstraintError(
            f"{field_name} is required."
        )

    return value


def require_integer(
    value,
    field_name,
    minimum=0,
):

    if type(value) is not int or value < minimum:

        raise SchedulingConstraintError(
            f"{field_name} must be an integer "
            f"greater than or equal to {minimum}."
        )

    return value


def require_boolean(value, field_name):

    if type(value) is not bool:

        raise SchedulingConstraintError(
            f"{field_name} must be a boolean."
        )

    return value


def require_timestamp(value):

    try:

        return normalize_timestamp(value)

    except CarbonIntensityError as exc:

        raise SchedulingConstraintError(
            str(exc)
        ) from exc


def require_profiles(
    profiles,
    field_name,
    *,
    allow_empty=False,
):

    if not isinstance(
        profiles,
        (set, frozenset, list, tuple),
    ):

        raise SchedulingConstraintError(
            f"{field_name} must be a collection."
        )

    for profile in profiles:

        require_text(
            profile,
            field_name,
        )

    normalized = frozenset(profiles)

    if not normalized and not allow_empty:

        raise SchedulingConstraintError(
            f"{field_name} cannot be empty."
        )

    return normalized


# ==================================================
# 2. WORKLOAD CONSTRAINTS
# ==================================================

@dataclass(frozen=True, slots=True)
class WorkloadConstraints:

    workload_id: str

    criticality: str

    cpu_millicores: int

    memory_mib: int

    allow_delay: bool

    allowed_execution_profiles: frozenset[str]

    deadline_at: datetime | None = None

    def __post_init__(self):

        require_text(
            self.workload_id,
            "Workload ID",
        )

        if self.criticality not in (
            "critical",
            "flexible",
        ):

            raise SchedulingConstraintError(
                "Unsupported workload criticality."
            )

        require_integer(
            self.cpu_millicores,
            "Requested CPU",
            minimum=1,
        )

        require_integer(
            self.memory_mib,
            "Requested memory",
            minimum=1,
        )

        require_boolean(
            self.allow_delay,
            "Delay permission",
        )

        profiles = require_profiles(
            self.allowed_execution_profiles,
            "Allowed execution profiles",
        )

        object.__setattr__(
            self,
            "allowed_execution_profiles",
            profiles,
        )

        if self.deadline_at is not None:

            object.__setattr__(
                self,
                "deadline_at",
                require_timestamp(
                    self.deadline_at
                ),
            )


# ==================================================
# 3. NODE CAPABILITIES
# ==================================================

@dataclass(frozen=True, slots=True)
class SchedulingNode:

    node_name: str

    region: str

    ready: bool

    available_cpu_millicores: int

    available_memory_mib: int

    supported_execution_profiles: frozenset[str]

    def __post_init__(self):

        require_text(
            self.node_name,
            "Node name",
        )

        require_text(
            self.region,
            "Node region",
        )

        require_boolean(
            self.ready,
            "Node readiness",
        )

        require_integer(
            self.available_cpu_millicores,
            "Available CPU",
        )

        require_integer(
            self.available_memory_mib,
            "Available memory",
        )

        profiles = require_profiles(
            self.supported_execution_profiles,
            "Supported execution profiles",
            allow_empty=True,
        )

        object.__setattr__(
            self,
            "supported_execution_profiles",
            profiles,
        )


# ==================================================
# 4. CANDIDATE EXECUTION OPTION
# ==================================================

@dataclass(frozen=True, slots=True)
class ExecutionCandidate:

    candidate_id: str

    node: SchedulingNode

    execution_profile: str

    planned_start_at: datetime

    estimated_runtime_seconds: int

    def __post_init__(self):

        require_text(
            self.candidate_id,
            "Candidate ID",
        )

        if not isinstance(
            self.node,
            SchedulingNode,
        ):

            raise SchedulingConstraintError(
                "Invalid scheduling node."
            )

        require_text(
            self.execution_profile,
            "Execution profile",
        )

        require_integer(
            self.estimated_runtime_seconds,
            "Estimated runtime",
            minimum=1,
        )

        object.__setattr__(
            self,
            "planned_start_at",
            require_timestamp(
                self.planned_start_at
            ),
        )

        # Reject unrepresentable completion times.
        try:

            self.estimated_finish_at

        except OverflowError as exc:

            raise SchedulingConstraintError(
                "Estimated completion time "
                "is outside the supported range."
            ) from exc

    @property
    def estimated_finish_at(self) -> datetime:

        return (
            self.planned_start_at
            + timedelta(
                seconds=self.estimated_runtime_seconds
            )
        )


# ==================================================
# 5. CANDIDATE EVALUATION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class CandidateEligibility:

    workload_id: str

    candidate_id: str

    node_name: str

    region: str

    execution_profile: str

    evaluated_at: datetime

    planned_start_at: datetime

    estimated_finish_at: datetime

    start_delay_seconds: float

    eligible: bool

    rejection_reasons: tuple[str, ...]

    @property
    def execution_authorized(self) -> bool:

        # Feasibility alone does not authorize
        # Kubernetes execution.
        return False


# ==================================================
# 6. EVALUATE EXECUTION FEASIBILITY
# ==================================================

def evaluate_candidate(
    workload: WorkloadConstraints,
    candidate: ExecutionCandidate,
    as_of: datetime,
) -> CandidateEligibility:

    """
    Evaluate an execution option against constraints.

    All rejection reasons are collected so the
    decision can be explained and audited.

    Current resource availability is only a
    provisional snapshot, not a future reservation.
    """

    if not isinstance(
        workload,
        WorkloadConstraints,
    ):

        raise SchedulingConstraintError(
            "Invalid workload constraints."
        )

    if not isinstance(
        candidate,
        ExecutionCandidate,
    ):

        raise SchedulingConstraintError(
            "Invalid execution candidate."
        )

    as_of = require_timestamp(as_of)

    reasons = []

    node = candidate.node

    start = candidate.planned_start_at

    finish = candidate.estimated_finish_at

    # 1. Node readiness.

    if not node.ready:

        reasons.append(
            "node_not_ready"
        )

    # 2. CPU capacity.

    if (
        node.available_cpu_millicores
        < workload.cpu_millicores
    ):

        reasons.append(
            "insufficient_cpu"
        )

    # 3. Memory capacity.

    if (
        node.available_memory_mib
        < workload.memory_mib
    ):

        reasons.append(
            "insufficient_memory"
        )

    # 4. Workload profile restrictions.

    if (
        candidate.execution_profile
        not in workload.allowed_execution_profiles
    ):

        reasons.append(
            "execution_profile_not_allowed"
        )

    # 5. Node execution capabilities.

    if (
        candidate.execution_profile
        not in node.supported_execution_profiles
    ):

        reasons.append(
            "execution_profile_not_supported"
        )

    # 6. Execution time validation.

    if start < as_of:

        reasons.append(
            "execution_start_in_past"
        )

    # 7. Delay restrictions.

    if start > as_of:

        if workload.criticality == "critical":

            reasons.append(
                "critical_workload_cannot_be_delayed"
            )

        if not workload.allow_delay:

            reasons.append(
                "workload_delay_not_permitted"
            )

        if workload.deadline_at is None:

            reasons.append(
                "delayed_execution_requires_deadline"
            )

    # 8. Deadline validation.

    if (
        workload.deadline_at is not None
        and finish > workload.deadline_at
    ):

        reasons.append(
            "estimated_completion_exceeds_deadline"
        )

    return CandidateEligibility(

        workload_id=workload.workload_id,

        candidate_id=candidate.candidate_id,

        node_name=node.node_name,

        region=node.region,

        execution_profile=(
            candidate.execution_profile
        ),

        evaluated_at=as_of,

        planned_start_at=start,

        estimated_finish_at=finish,

        start_delay_seconds=(
            start - as_of
        ).total_seconds(),

        eligible=not reasons,

        rejection_reasons=tuple(reasons),
    )
