
"""
CarbonFlow-Edge unified carbon-aware scheduler.

Milestone 5.14.5

Joint WHERE, WHEN and WHICH candidate evaluation.

Uses:
- Existing workload constraint engine.
- Existing execution profile energy contracts.
- Complete execution-window carbon forecasts.
- Decimal-based emissions calculations.
- Performance-first reference selection.
- Conservative evidence comparability checks.

Advisory only. No external requests, database writes,
Kubernetes actions or automatic workload execution.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, localcontext
from typing import Iterable

from backend.app.services.carbon_emissions import (
    CarbonCalculationError,
    calculate_carbon_emissions,
    validate_decimal,
)

from backend.app.services.carbon_intensity import (
    CarbonIntensityError,
    CarbonIntensityUnavailable,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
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

from backend.app.services.which_scheduler import (
    WhichProfileOption,
)

from backend.app.services.when_scheduler import (
    ExecutionWindowForecast,
    evaluate_window_forecast,
)


UNIFIED_POLICY = "joint_carbon_minimization_v1"

DEFAULT_MIN_IMPROVEMENT_PERCENT = Decimal("5")


# ==================================================
# 1. CANDIDATE CARBON EVALUATION
# ==================================================

@dataclass(frozen=True, slots=True)
class UnifiedCandidateEvaluation:

    option: WhichProfileOption

    eligibility: CandidateEligibility

    rejection_reasons: tuple[str, ...]

    window_forecast: ExecutionWindowForecast | None

    predicted_emissions_gco2e: Decimal | None

    score_status: str

    @property
    def candidate(self) -> ExecutionCandidate:
        return self.option.candidate

    @property
    def eligible(self) -> bool:
        return not self.rejection_reasons

    @property
    def estimated_energy_joules(self) -> Decimal | None:

        estimate = self.option.energy_estimate

        if estimate is None:
            return None

        return estimate.estimated_energy_joules

    @property
    def carbon_intensity(self) -> Decimal | None:

        if self.window_forecast is None:
            return None

        return (
            self.window_forecast
            .weighted_carbon_intensity_gco2e_per_kwh
        )

    @property
    def comparison_key(self) -> tuple | None:

        if self.predicted_emissions_gco2e is None:
            return None

        return (
            self.option.energy_estimate.comparison_key,
            self.window_forecast.comparison_key,
        )


# ==================================================
# 2. UNIFIED SELECTION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class UnifiedSelectionResult:

    workload_id: str

    evaluated_at: datetime

    policy: str

    evaluations: tuple[UnifiedCandidateEvaluation, ...]

    performance_reference: UnifiedCandidateEvaluation | None

    recommended_candidate: UnifiedCandidateEvaluation | None

    decision_reason: str

    minimum_improvement_percent: Decimal

    carbon_comparison_available: bool

    carbon_optimized: bool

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
    def scored_count(self) -> int:

        return sum(
            item.predicted_emissions_gco2e is not None
            for item in self.evaluations
        )

    @property
    def predicted_reduction_percent(self) -> Decimal | None:

        if not self.carbon_optimized:
            return None

        return reduction_percent(
            self.performance_reference.predicted_emissions_gco2e,
            self.recommended_candidate.predicted_emissions_gco2e,
        )

    @property
    def execution_authorized(self) -> bool:
        return False


# ==================================================
# 3. IMPROVEMENT CALCULATION
# ==================================================

def reduction_percent(
    reference: Decimal,
    selected: Decimal,
) -> Decimal:

    if reference <= 0:

        raise SchedulingConstraintError(
            "Positive reference emissions required."
        )

    with localcontext(Context(prec=40)):

        return (
            (reference - selected)
            / reference
            * Decimal("100")
        )


def validate_improvement_threshold(value) -> Decimal:

    try:

        threshold = validate_decimal(
            value,
            "Minimum improvement",
        )

    except CarbonCalculationError as exc:

        raise SchedulingConstraintError(
            str(exc)
        ) from exc

    if threshold > Decimal("100"):

        raise SchedulingConstraintError(
            "Minimum improvement cannot exceed 100 percent."
        )

    return threshold


# ==================================================
# 4. PERFORMANCE REFERENCE
# ==================================================

def performance_key(item: UnifiedCandidateEvaluation):

    candidate = item.candidate

    return (
        candidate.estimated_finish_at,
        candidate.planned_start_at,
        candidate.node.node_name,
        candidate.execution_profile,
        candidate.candidate_id,
    )


# ==================================================
# 5. EVALUATE AN INDIVIDUAL OPTION
# ==================================================

def evaluate_option(
    workload: WorkloadConstraints,
    option: WhichProfileOption,
    forecasts: tuple[CarbonIntensityForecast, ...],
    as_of: datetime,
    workload_equivalence_key: str,
) -> UnifiedCandidateEvaluation:

    candidate = option.candidate

    eligibility = evaluate_candidate(
        workload,
        candidate,
        as_of,
    )

    reasons = list(eligibility.rejection_reasons)

    if option.equivalence_key != workload_equivalence_key:

        reasons.append(
            "workload_equivalence_not_confirmed"
        )

    def result(
        status,
        window=None,
        emissions=None,
    ):

        return UnifiedCandidateEvaluation(
            option=option,
            eligibility=eligibility,
            rejection_reasons=tuple(reasons),
            window_forecast=window,
            predicted_emissions_gco2e=emissions,
            score_status=status,
        )

    if reasons:

        return result("candidate_ineligible")

    energy = option.energy_estimate

    if energy is None:

        return result("energy_estimate_missing")

    if energy.energy_scope != "whole_device":

        return result("whole_device_energy_required")

    try:

        window = evaluate_window_forecast(
            candidate,
            forecasts,
            as_of,
        )

    except CarbonIntensityUnavailable:

        return result(
            "forecast_unavailable_or_incomplete"
        )

    except CarbonIntensityError:

        return result(
            "forecast_invalid_or_conflicting"
        )

    # Reuse the mathematical calculation service.
    # These inputs are estimates, not observations.

    calculation = calculate_carbon_emissions(

        energy.estimated_energy_joules,

        window.weighted_carbon_intensity_gco2e_per_kwh,
    )

    return result(
        "scored",
        window=window,
        emissions=calculation.estimated_emissions_gco2e,
    )


# ==================================================
# 6. UNIFIED SCHEDULING STRATEGY
# ==================================================

def select_unified(
    workload: WorkloadConstraints,
    options: Iterable[WhichProfileOption],
    forecasts: Iterable[CarbonIntensityForecast],
    as_of: datetime,
    *,
    workload_equivalence_key: str,
    minimum_improvement_percent=(
        DEFAULT_MIN_IMPROVEMENT_PERCENT
    ),
) -> UnifiedSelectionResult:

    """
    Evaluate joint execution alternatives.

    A feasible immediate reference must exist.

    Carbon optimization requires complete comparable
    evidence for all feasible supplied candidates.

    Critical workloads retain the immediate
    performance reference.

    Returned recommendations never authorize execution.
    """

    if not isinstance(workload, WorkloadConstraints):

        raise SchedulingConstraintError(
            "Invalid workload constraints."
        )

    as_of = require_timestamp(as_of)

    require_text(
        workload_equivalence_key,
        "Workload equivalence key",
    )

    threshold = validate_improvement_threshold(
        minimum_improvement_percent
    )

    try:

        options = tuple(options)
        forecasts = tuple(forecasts)

    except TypeError as exc:

        raise SchedulingConstraintError(
            "Options and forecasts must be iterable."
        ) from exc

    seen_ids = set()
    seen_combinations = set()
    node_snapshots = {}

    # ==============================================
    # 6.1 VALIDATE JOINT CANDIDATE IDENTITIES
    # ==============================================

    for option in options:

        if not isinstance(option, WhichProfileOption):

            raise SchedulingConstraintError(
                "Invalid execution profile option."
            )

        candidate = option.candidate

        if candidate.candidate_id in seen_ids:

            raise SchedulingConstraintError(
                "Duplicate execution candidate ID."
            )

        combination = (
            candidate.node.node_name,
            candidate.execution_profile,
            candidate.planned_start_at,
        )

        if combination in seen_combinations:

            raise SchedulingConstraintError(
                "Duplicate joint execution combination."
            )

        node_name = candidate.node.node_name

        if node_name in node_snapshots:

            if node_snapshots[node_name] != candidate.node:

                raise SchedulingConstraintError(
                    "Inconsistent node snapshot."
                )

        else:

            node_snapshots[node_name] = candidate.node

        seen_ids.add(candidate.candidate_id)

        seen_combinations.add(combination)

    # ==============================================
    # 6.2 EVALUATE ALL CANDIDATES
    # ==============================================

    evaluations = tuple(

        evaluate_option(
            workload,
            option,
            forecasts,
            as_of,
            workload_equivalence_key,
        )

        for option in sorted(
            options,
            key=lambda item: item.candidate.candidate_id,
        )
    )

    feasible = tuple(

        item

        for item in evaluations

        if item.eligible
    )

    immediate = tuple(

        item

        for item in feasible

        if item.candidate.planned_start_at == as_of
    )

    reference = min(
        immediate,
        key=performance_key,
        default=None,
    )

    def result(
        selected,
        reason,
        comparable=False,
        optimized=False,
    ):

        return UnifiedSelectionResult(
            workload_id=workload.workload_id,
            evaluated_at=as_of,
            policy=UNIFIED_POLICY,
            evaluations=evaluations,
            performance_reference=reference,
            recommended_candidate=selected,
            decision_reason=reason,
            minimum_improvement_percent=threshold,
            carbon_comparison_available=comparable,
            carbon_optimized=optimized,
        )

    # ==============================================
    # 6.3 SAFE FALLBACK CONDITIONS
    # ==============================================

    if not evaluations:

        return result(
            None,
            "no_execution_candidates",
        )

    if not feasible:

        return result(
            None,
            "no_eligible_execution_candidates",
        )

    if reference is None:

        return result(
            None,
            "no_feasible_immediate_reference",
        )

    if workload.criticality == "critical":

        return result(
            reference,
            "critical_workload_performance_first",
        )

    if len(feasible) == 1:

        return result(
            reference,
            "only_one_eligible_execution_candidate",
        )

    # ==============================================
    # 6.4 REQUIRE COMPLETE COMPARABLE EVIDENCE
    # ==============================================

    if any(
        item.predicted_emissions_gco2e is None
        for item in feasible
    ):

        return result(
            reference,
            "carbon_evidence_incomplete",
        )

    comparison_keys = {

        item.comparison_key

        for item in feasible
    }

    if len(comparison_keys) != 1:

        return result(
            reference,
            "carbon_evidence_not_comparable",
        )

    # ==============================================
    # 6.5 RANK BY PREDICTED EMISSIONS
    # ==============================================

    best = min(

        feasible,

        key=lambda item: (

            item.predicted_emissions_gco2e,

            *performance_key(item),
        ),
    )

    reference_emissions = (
        reference.predicted_emissions_gco2e
    )

    best_emissions = (
        best.predicted_emissions_gco2e
    )

    # Never delay or change execution merely
    # because two emissions estimates are equal.

    if best_emissions >= reference_emissions:

        return result(
            reference,
            "reference_already_lowest_predicted_carbon",
            comparable=True,
        )

    # The reference is necessarily positive here
    # because best emissions cannot be negative.

    improvement = reduction_percent(
        reference_emissions,
        best_emissions,
    )

    if improvement < threshold:

        return result(
            reference,
            "predicted_improvement_below_threshold",
            comparable=True,
        )

    return result(
        best,
        "lower_predicted_carbon_execution_candidate",
        comparable=True,
        optimized=True,
    )
