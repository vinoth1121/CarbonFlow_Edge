
"""
CarbonFlow-Edge WHERE scheduling strategy.

Milestone 5.14.2

Features:
- Workload constraint integration.
- Deterministic node ranking.
- Runtime and resource headroom evaluation.
- Rejected candidate explanations.
- Duplicate candidate and node detection.
- Explicit unavailable result.

Performance-first reference policy.

No carbon optimization, Kubernetes actions,
database writes or automatic execution.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from backend.app.services.scheduling_constraints import (
    CandidateEligibility,
    ExecutionCandidate,
    SchedulingConstraintError,
    WorkloadConstraints,
    evaluate_candidate,
    require_text,
    require_timestamp,
)


WHERE_POLICY = "runtime_then_resource_headroom_v1"


# ==================================================
# 1. NODE EVALUATION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class WhereNodeEvaluation:

    candidate: ExecutionCandidate

    eligibility: CandidateEligibility

    remaining_cpu_millicores: int

    remaining_memory_mib: int

    @property
    def node_name(self) -> str:
        return self.candidate.node.node_name

    @property
    def region(self) -> str:
        return self.candidate.node.region

    @property
    def eligible(self) -> bool:
        return self.eligibility.eligible

    @property
    def estimated_runtime_seconds(self) -> int:
        return self.candidate.estimated_runtime_seconds

    @property
    def rejection_reasons(self) -> tuple[str, ...]:
        return self.eligibility.rejection_reasons


# ==================================================
# 2. WHERE SELECTION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class WhereSelectionResult:

    workload_id: str

    execution_profile: str

    evaluated_at: datetime

    policy: str

    ranked_candidates: tuple[WhereNodeEvaluation, ...]

    rejected_candidates: tuple[WhereNodeEvaluation, ...]

    @property
    def available(self) -> bool:
        return bool(self.ranked_candidates)

    @property
    def recommended_node(self) -> WhereNodeEvaluation | None:

        if not self.ranked_candidates:
            return None

        return self.ranked_candidates[0]

    @property
    def eligible_count(self) -> int:
        return len(self.ranked_candidates)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected_candidates)

    @property
    def total_candidates(self) -> int:
        return self.eligible_count + self.rejected_count

    @property
    def decision_reason(self) -> str:

        if self.total_candidates == 0:
            return "no_execution_candidates"

        if not self.available:
            return "no_eligible_nodes"

        return "highest_ranked_feasible_node"

    @property
    def carbon_optimized(self) -> bool:
        return False

    @property
    def execution_authorized(self) -> bool:
        return False


# ==================================================
# 3. DETERMINISTIC RANKING POLICY
# ==================================================

def ranking_key(evaluation: WhereNodeEvaluation):

    """
    Prefer:
    1. Shorter estimated runtime.
    2. Greater remaining CPU capacity.
    3. Greater remaining memory capacity.
    4. Alphabetical node name.

    Resource headroom is a provisional snapshot,
    not a reservation or utilization forecast.
    """

    return (
        evaluation.estimated_runtime_seconds,
        -evaluation.remaining_cpu_millicores,
        -evaluation.remaining_memory_mib,
        evaluation.node_name,
        evaluation.candidate.candidate_id,
    )


# ==================================================
# 4. WHERE NODE SELECTION
# ==================================================

def select_where(
    workload: WorkloadConstraints,
    candidates: Iterable[ExecutionCandidate],
    as_of: datetime,
    *,
    execution_profile: str,
) -> WhereSelectionResult:

    """
    Select the highest-ranked feasible execution node.

    All candidates must use the same requested
    execution profile and immediate execution time.

    Each node may appear only once.

    Future execution times and alternative profiles
    belong to the WHEN and WHICH strategies.

    Returns an advisory result only.
    """

    if not isinstance(
        workload,
        WorkloadConstraints,
    ):
        raise SchedulingConstraintError(
            "Invalid workload constraints."
        )

    as_of = require_timestamp(as_of)

    execution_profile = require_text(
        execution_profile,
        "Execution profile",
    )

    try:
        candidates = tuple(candidates)

    except TypeError as exc:
        raise SchedulingConstraintError(
            "Candidates must be an iterable collection."
        ) from exc

    seen_candidate_ids = set()
    seen_node_names = set()

    eligible = []
    rejected = []

    for candidate in candidates:

        if not isinstance(
            candidate,
            ExecutionCandidate,
        ):
            raise SchedulingConstraintError(
                "Invalid execution candidate."
            )

        if candidate.candidate_id in seen_candidate_ids:
            raise SchedulingConstraintError(
                "Duplicate execution candidate ID."
            )

        if candidate.node.node_name in seen_node_names:
            raise SchedulingConstraintError(
                "Duplicate candidate node name."
            )

        if candidate.execution_profile != execution_profile:
            raise SchedulingConstraintError(
                "WHERE candidates must use the "
                "same execution profile."
            )

        if candidate.planned_start_at != as_of:
            raise SchedulingConstraintError(
                "WHERE candidates must use "
                "immediate execution time."
            )

        seen_candidate_ids.add(
            candidate.candidate_id
        )

        seen_node_names.add(
            candidate.node.node_name
        )

        # Reuse the verified constraint engine.

        eligibility = evaluate_candidate(
            workload=workload,
            candidate=candidate,
            as_of=as_of,
        )

        evaluation = WhereNodeEvaluation(

            candidate=candidate,

            eligibility=eligibility,

            remaining_cpu_millicores=(
                candidate.node.available_cpu_millicores
                - workload.cpu_millicores
            ),

            remaining_memory_mib=(
                candidate.node.available_memory_mib
                - workload.memory_mib
            ),
        )

        if evaluation.eligible:
            eligible.append(evaluation)

        else:
            rejected.append(evaluation)

    # Deterministic ordering.

    ranked_candidates = tuple(
        sorted(
            eligible,
            key=ranking_key,
        )
    )

    rejected_candidates = tuple(
        sorted(
            rejected,
            key=lambda item: (
                item.node_name,
                item.candidate.candidate_id,
            ),
        )
    )

    return WhereSelectionResult(

        workload_id=workload.workload_id,

        execution_profile=execution_profile,

        evaluated_at=as_of,

        policy=WHERE_POLICY,

        ranked_candidates=ranked_candidates,

        rejected_candidates=rejected_candidates,
    )
