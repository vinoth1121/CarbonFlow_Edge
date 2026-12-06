
"""
CarbonFlow-Edge WHICH scheduling strategy.

Milestone 5.14.4

Features:
- Execution profile compatibility.
- Workload equivalence declarations.
- Energy-aware profile selection.
- Comparable whole-device energy estimates.
- Performance-first fallback.
- Deterministic recommendations.

All recommendations are advisory.

No hardware activation, external requests,
database writes or Kubernetes execution.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, localcontext
from typing import Iterable

from backend.app.services.carbon_emissions import (
    CarbonCalculationError,
    validate_decimal,
)

from backend.app.services.scheduling_constraints import (
    CandidateEligibility,
    ExecutionCandidate,
    SchedulingConstraintError,
    WorkloadConstraints,
    evaluate_candidate,
    require_text,
    require_timestamp,
)


WHICH_POLICY = "comparable_energy_then_runtime_v1"


# ==================================================
# 1. PROFILE ENERGY ESTIMATE
# ==================================================

@dataclass(frozen=True, slots=True)
class ProfileEnergyEstimate:

    estimated_energy_joules: Decimal

    energy_scope: str

    source: str

    method: str

    def __post_init__(self):

        try:

            energy = validate_decimal(
                self.estimated_energy_joules,
                "Estimated energy",
            )

        except CarbonCalculationError as exc:

            raise SchedulingConstraintError(
                str(exc)
            ) from exc

        if energy <= 0:

            raise SchedulingConstraintError(
                "Estimated execution energy "
                "must be positive."
            )

        if self.energy_scope not in (
            "whole_device",
            "attributed_cpu_package",
        ):

            raise SchedulingConstraintError(
                "Unsupported energy estimation scope."
            )

        require_text(
            self.source,
            "Energy estimate source",
        )

        require_text(
            self.method,
            "Energy estimation method",
        )

        object.__setattr__(
            self,
            "estimated_energy_joules",
            energy,
        )

    @property
    def comparison_key(self) -> tuple[str, ...]:

        return (
            self.energy_scope,
            self.source,
            self.method,
        )


# ==================================================
# 2. EXECUTION PROFILE OPTION
# ==================================================

@dataclass(frozen=True, slots=True)
class WhichProfileOption:

    candidate: ExecutionCandidate

    equivalence_key: str | None

    energy_estimate: ProfileEnergyEstimate | None = None

    def __post_init__(self):

        if not isinstance(
            self.candidate,
            ExecutionCandidate,
        ):

            raise SchedulingConstraintError(
                "Invalid execution candidate."
            )

        if self.equivalence_key is not None:

            require_text(
                self.equivalence_key,
                "Workload equivalence key",
            )

        if (

            self.energy_estimate is not None

            and not isinstance(
                self.energy_estimate,
                ProfileEnergyEstimate,
            )
        ):

            raise SchedulingConstraintError(
                "Invalid profile energy estimate."
            )


# ==================================================
# 3. PROFILE EVALUATION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class WhichProfileEvaluation:

    option: WhichProfileOption

    eligibility: CandidateEligibility

    rejection_reasons: tuple[str, ...]

    @property
    def candidate(self) -> ExecutionCandidate:

        return self.option.candidate

    @property
    def execution_profile(self) -> str:

        return self.candidate.execution_profile

    @property
    def eligible(self) -> bool:

        return not self.rejection_reasons

    @property
    def estimated_energy_joules(
        self,
    ) -> Decimal | None:

        if self.option.energy_estimate is None:

            return None

        return (
            self.option.energy_estimate
            .estimated_energy_joules
        )


# ==================================================
# 4. WHICH SELECTION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class WhichSelectionResult:

    workload_id: str

    evaluated_at: datetime

    policy: str

    evaluations: tuple[WhichProfileEvaluation, ...]

    performance_reference: WhichProfileEvaluation | None

    recommended_candidate: WhichProfileEvaluation | None

    decision_reason: str

    energy_comparison_available: bool

    energy_optimized: bool

    @property
    def available(self) -> bool:

        return self.recommended_candidate is not None

    @property
    def eligible_count(self) -> int:

        return sum(
            item.eligible
            for item in self.evaluations
        )

    @property
    def rejected_count(self) -> int:

        return len(self.evaluations) - self.eligible_count

    @property
    def recommended_profile(self) -> str | None:

        if self.recommended_candidate is None:

            return None

        return (
            self.recommended_candidate
            .execution_profile
        )

    @property
    def predicted_energy_reduction_percent(
        self,
    ) -> Decimal | None:

        if not self.energy_optimized:

            return None

        baseline = (
            self.performance_reference
            .estimated_energy_joules
        )

        selected = (
            self.recommended_candidate
            .estimated_energy_joules
        )

        with localcontext(Context(prec=40)):

            return (
                (baseline - selected)
                / baseline
                * Decimal("100")
            )

    @property
    def carbon_optimized(self) -> bool:

        # Carbon-aware scoring is a separate milestone.

        return False

    @property
    def execution_authorized(self) -> bool:

        return False


# ==================================================
# 5. REFERENCE PERFORMANCE POLICY
# ==================================================

def performance_key(
    item: WhichProfileEvaluation,
):

    return (
        item.candidate.estimated_runtime_seconds,
        item.execution_profile,
        item.candidate.candidate_id,
    )


# ==================================================
# 6. WHICH PROFILE SELECTION
# ==================================================

def select_which(
    workload: WorkloadConstraints,
    options: Iterable[WhichProfileOption],
    as_of: datetime,
    *,
    workload_equivalence_key: str,
) -> WhichSelectionResult:

    """
    Select an execution profile on a fixed node.

    All options must describe immediate execution.

    Workload equivalence is supplied by the caller.
    It is a prerequisite declaration, not independent
    proof of output accuracy or semantic equivalence.

    Energy optimization requires comparable
    whole-device estimates for all eligible options.

    Otherwise, use the fastest eligible profile.

    No execution or hardware changes are authorized.
    """

    if not isinstance(
        workload,
        WorkloadConstraints,
    ):

        raise SchedulingConstraintError(
            "Invalid workload constraints."
        )

    as_of = require_timestamp(as_of)

    require_text(
        workload_equivalence_key,
        "Workload equivalence key",
    )

    try:

        options = tuple(options)

    except TypeError as exc:

        raise SchedulingConstraintError(
            "Options must be an iterable collection."
        ) from exc

    seen_ids = set()
    seen_profiles = set()

    reference_node = None

    evaluations = []

    # ==============================================
    # 6.1 VALIDATE AND EVALUATE OPTIONS
    # ==============================================

    for option in options:

        if not isinstance(
            option,
            WhichProfileOption,
        ):

            raise SchedulingConstraintError(
                "Invalid execution profile option."
            )

        candidate = option.candidate

        if candidate.candidate_id in seen_ids:

            raise SchedulingConstraintError(
                "Duplicate execution candidate ID."
            )

        if candidate.execution_profile in seen_profiles:

            raise SchedulingConstraintError(
                "Duplicate execution profile."
            )

        if candidate.planned_start_at != as_of:

            raise SchedulingConstraintError(
                "WHICH candidates must use "
                "immediate execution time."
            )

        if reference_node is None:

            reference_node = candidate.node

        elif candidate.node != reference_node:

            raise SchedulingConstraintError(
                "WHICH candidates must use "
                "the same node snapshot."
            )

        seen_ids.add(
            candidate.candidate_id
        )

        seen_profiles.add(
            candidate.execution_profile
        )

        eligibility = evaluate_candidate(
            workload,
            candidate,
            as_of,
        )

        reasons = list(
            eligibility.rejection_reasons
        )

        if option.equivalence_key != workload_equivalence_key:

            reasons.append(
                "workload_equivalence_not_confirmed"
            )

        evaluations.append(

            WhichProfileEvaluation(

                option=option,

                eligibility=eligibility,

                rejection_reasons=tuple(reasons),
            )
        )

    evaluations = tuple(

        sorted(

            evaluations,

            key=lambda item: (
                item.execution_profile,
                item.candidate.candidate_id,
            ),
        )
    )

    eligible = tuple(

        item

        for item in evaluations

        if item.eligible
    )

    performance_reference = min(
        eligible,
        key=performance_key,
        default=None,
    )

    def result(
        selected,
        reason,
        comparable=False,
        optimized=False,
    ):

        return WhichSelectionResult(

            workload_id=workload.workload_id,

            evaluated_at=as_of,

            policy=WHICH_POLICY,

            evaluations=evaluations,

            performance_reference=performance_reference,

            recommended_candidate=selected,

            decision_reason=reason,

            energy_comparison_available=comparable,

            energy_optimized=optimized,
        )

    # ==============================================
    # 6.2 NO FEASIBLE OPTIONS
    # ==============================================

    if not evaluations:

        return result(
            None,
            "no_execution_profiles",
        )

    if not eligible:

        return result(
            None,
            "no_eligible_execution_profiles",
        )

    if len(eligible) == 1:

        return result(
            performance_reference,
            "only_one_eligible_execution_profile",
        )

    # ==============================================
    # 6.3 ENERGY DATA AVAILABILITY
    # ==============================================

    estimates = tuple(

        item.option.energy_estimate

        for item in eligible
    )

    if any(
        estimate is None
        for estimate in estimates
    ):

        return result(
            performance_reference,
            "energy_estimates_incomplete",
        )

    # CPU-package energy alone cannot establish
    # complete CPU vs accelerator energy efficiency.

    if any(

        estimate.energy_scope != "whole_device"

        for estimate in estimates
    ):

        return result(
            performance_reference,
            "whole_device_energy_required",
        )

    # ==============================================
    # 6.4 METHODOLOGICAL COMPARABILITY
    # ==============================================

    comparison_keys = {

        estimate.comparison_key

        for estimate in estimates
    }

    if len(comparison_keys) != 1:

        return result(
            performance_reference,
            "energy_estimates_not_comparable",
        )

    # ==============================================
    # 6.5 ENERGY-AWARE RANKING
    # ==============================================

    best = min(

        eligible,

        key=lambda item: (

            item.estimated_energy_joules,

            *performance_key(item),
        ),
    )

    if (

        best.estimated_energy_joules

        >= performance_reference.estimated_energy_joules
    ):

        return result(

            performance_reference,

            "reference_already_lowest_estimated_energy",

            comparable=True,
        )

    return result(

        best,

        "lower_estimated_energy_execution_profile",

        comparable=True,

        optimized=True,
    )
