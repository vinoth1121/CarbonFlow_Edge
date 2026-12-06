
"""
CarbonFlow-Edge orchestration decision engine.

Milestone 5.14.6

Supported operating modes:
    OBSERVE - shadow evaluation only.
    ADVISE  - expose a non-binding recommendation.
    ENFORCE - explicitly disabled.

Reuses the verified unified scheduler.

No database writes, external requests, Kubernetes
actions or automatic workload execution.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Iterable

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
    WorkloadConstraints,
)

from backend.app.services.which_scheduler import (
    WhichProfileOption,
)

from backend.app.services.unified_scheduler import (
    DEFAULT_MIN_IMPROVEMENT_PERCENT,
    UnifiedCandidateEvaluation,
    UnifiedSelectionResult,
    select_unified,
)


DECISION_POLICY = "observe_advise_guard_v1"


# ==================================================
# 1. OPERATING MODES
# ==================================================

class DecisionMode(StrEnum):

    OBSERVE = "observe"

    ADVISE = "advise"

    ENFORCE = "enforce"


class EnforcementDisabledError(SchedulingConstraintError):
    """Automatic enforcement is not enabled."""


def normalize_mode(value) -> DecisionMode:

    if not isinstance(value, str):

        raise SchedulingConstraintError(
            "Invalid decision mode."
        )

    try:

        mode = DecisionMode(value)

    except ValueError as exc:

        raise SchedulingConstraintError(
            "Unsupported decision mode."
        ) from exc

    if mode == DecisionMode.ENFORCE:

        raise EnforcementDisabledError(
            "Enforce mode is disabled. "
            "No workload execution is authorized."
        )

    return mode


# ==================================================
# 2. ORCHESTRATION DECISION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class OrchestrationDecision:

    mode: DecisionMode

    policy: str

    evaluation: UnifiedSelectionResult

    @property
    def workload_id(self) -> str:

        return self.evaluation.workload_id

    @property
    def evaluated_at(self) -> datetime:

        return self.evaluation.evaluated_at

    @property
    def reference_candidate(
        self,
    ) -> UnifiedCandidateEvaluation | None:

        return self.evaluation.performance_reference

    @property
    def shadow_candidate(
        self,
    ) -> UnifiedCandidateEvaluation | None:

        return self.evaluation.recommended_candidate

    @property
    def recommendation(
        self,
    ) -> UnifiedCandidateEvaluation | None:

        # Observe mode must not publish an
        # execution recommendation.

        if self.mode != DecisionMode.ADVISE:

            return None

        return self.evaluation.recommended_candidate

    @property
    def recommendation_available(self) -> bool:

        return self.recommendation is not None

    @property
    def shadow_result_available(self) -> bool:

        return self.shadow_candidate is not None

    @property
    def decision_status(self) -> str:

        if not self.evaluation.available:

            return "unavailable"

        if self.mode == DecisionMode.OBSERVE:

            return "observed"

        if self.evaluation.carbon_optimized:

            return "carbon_recommendation"

        return "reference_recommendation"

    @property
    def decision_reason(self) -> str:

        return self.evaluation.decision_reason

    @property
    def shadow_carbon_optimized(self) -> bool:

        return self.evaluation.carbon_optimized

    @property
    def shadow_predicted_reduction_percent(
        self,
    ) -> Decimal | None:

        return self.evaluation.predicted_reduction_percent

    @property
    def recommendation_predicted_reduction_percent(
        self,
    ) -> Decimal | None:

        if not self.recommendation_available:

            return None

        return self.evaluation.predicted_reduction_percent

    @property
    def review_required(self) -> bool:

        return self.recommendation_available

    @property
    def automatic_actions_enabled(self) -> bool:

        return False

    @property
    def execution_authorized(self) -> bool:

        return False

    @property
    def workload_mutation_authorized(self) -> bool:

        return False


# ==================================================
# 3. DECISION ENGINE
# ==================================================

def evaluate_decision(
    workload: WorkloadConstraints,
    options: Iterable[WhichProfileOption],
    forecasts: Iterable[CarbonIntensityForecast],
    as_of: datetime,
    *,
    workload_equivalence_key: str,
    mode: DecisionMode | str = DecisionMode.OBSERVE,
    minimum_improvement_percent=(
        DEFAULT_MIN_IMPROVEMENT_PERCENT
    ),
) -> OrchestrationDecision:

    """
    Evaluate the unified scheduler in a permitted mode.

    Observe:
        Calculate and retain the shadow decision,
        but do not publish a recommendation.

    Advise:
        Publish a non-binding recommendation
        for review.

    Enforce:
        Reject before evaluating scheduling inputs.

    This function never authorizes execution.
    """

    mode = normalize_mode(mode)

    evaluation = select_unified(

        workload=workload,

        options=options,

        forecasts=forecasts,

        as_of=as_of,

        workload_equivalence_key=(
            workload_equivalence_key
        ),

        minimum_improvement_percent=(
            minimum_improvement_percent
        ),
    )

    return OrchestrationDecision(

        mode=mode,

        policy=DECISION_POLICY,

        evaluation=evaluation,
    )
