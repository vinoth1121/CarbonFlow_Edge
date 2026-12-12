
"""
CarbonFlow-Edge WHEN scheduling strategy.

Milestone 5.14.3

Evaluates alternative execution times using
deadline-aware workload constraints and complete
hourly carbon forecast coverage.

Assumes identical workload energy across execution
windows and uniform power during each execution.

No external API calls, database writes, Kubernetes
actions or automatic workload delay.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, localcontext
from typing import Iterable

from backend.app.services.scheduling_constraints import (
    CandidateEligibility,
    ExecutionCandidate,
    SchedulingConstraintError,
    WorkloadConstraints,
    evaluate_candidate,
    require_timestamp,
)

from backend.app.services.carbon_intensity import (
    CarbonIntensityError,
    CarbonIntensityUnavailable,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
    FORECAST_MAX_HORIZON,
    select_forecast,
)


WHEN_POLICY = "forecast_interval_weighted_v1"


# ==================================================
# 1. EXECUTION WINDOW FORECAST
# ==================================================

@dataclass(frozen=True, slots=True)
class ExecutionWindowForecast:

    weighted_carbon_intensity_gco2e_per_kwh: Decimal

    forecasts: tuple[CarbonIntensityForecast, ...]

    coverage_seconds: int

    @property
    def comparison_key(self) -> tuple[str, ...]:

        first = self.forecasts[0]

        return (
            first.source,
            first.forecast_method,
            first.unit,
            first.intensity_type,
            first.emission_factor_type,
            first.accounting_basis,
        )


# ==================================================
# 2. CANDIDATE EVALUATION
# ==================================================

@dataclass(frozen=True, slots=True)
class WhenCandidateEvaluation:

    candidate: ExecutionCandidate

    eligibility: CandidateEligibility

    window_forecast: ExecutionWindowForecast | None

    forecast_status: str

    @property
    def eligible(self) -> bool:
        return self.eligibility.eligible

    @property
    def rejection_reasons(self) -> tuple[str, ...]:
        return self.eligibility.rejection_reasons

    @property
    def carbon_intensity(self) -> Decimal | None:

        if self.window_forecast is None:
            return None

        return (
            self.window_forecast
            .weighted_carbon_intensity_gco2e_per_kwh
        )


# ==================================================
# 3. WHEN SELECTION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class WhenSelectionResult:

    workload_id: str

    evaluated_at: datetime

    policy: str

    evaluations: tuple[WhenCandidateEvaluation, ...]

    immediate_candidate: WhenCandidateEvaluation | None

    recommended_candidate: WhenCandidateEvaluation | None

    decision_reason: str

    forecast_optimized: bool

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
    def recommended_start_at(self) -> datetime | None:

        if self.recommended_candidate is None:
            return None

        return (
            self.recommended_candidate
            .candidate.planned_start_at
        )

    @property
    def predicted_intensity_reduction_percent(
        self,
    ) -> Decimal | None:

        if not self.forecast_optimized:
            return None

        baseline = self.immediate_candidate.carbon_intensity

        selected = self.recommended_candidate.carbon_intensity

        with localcontext(Context(prec=40)):

            return (
                (baseline - selected)
                / baseline
                * Decimal("100")
            )

    @property
    def execution_authorized(self) -> bool:

        return False


# ==================================================
# 4. COMPLETE EXECUTION WINDOW FORECAST
# ==================================================

def evaluate_window_forecast(
    candidate: ExecutionCandidate,
    forecasts: Iterable[CarbonIntensityForecast],
    as_of: datetime,
) -> ExecutionWindowForecast:

    """
    Calculate time-weighted average carbon intensity
    across the complete estimated execution window.

    Each forecast must be available at decision time.

    Missing or conflicting hourly forecasts prevent
    the complete window from being scored.

    Time weighting assumes uniform execution power.
    """

    if not isinstance(candidate, ExecutionCandidate):

        raise SchedulingConstraintError(
            "Invalid execution candidate."
        )

    as_of = require_timestamp(as_of)

    start = candidate.planned_start_at
    finish = candidate.estimated_finish_at

    if start < as_of:

        raise CarbonIntensityError(
            "Execution window begins in the past."
        )

    if finish - as_of > FORECAST_MAX_HORIZON:

        raise CarbonIntensityUnavailable(
            "Execution exceeds forecast horizon."
        )

    forecasts = tuple(forecasts)

    cursor = start

    selected = []

    comparison_key = None

    total_microseconds = 0

    with localcontext(Context(prec=40)):

        weighted_total = Decimal("0")

        while cursor < finish:

            forecast = select_forecast(

                forecasts=forecasts,

                region=candidate.node.region,

                target_at=cursor,

                as_of=as_of,
            )

            key = (
                forecast.source,
                forecast.forecast_method,
                forecast.unit,
                forecast.intensity_type,
                forecast.emission_factor_type,
                forecast.accounting_basis,
            )

            if comparison_key is None:

                comparison_key = key

            elif key != comparison_key:

                raise CarbonIntensityError(
                    "Execution window mixes "
                    "incompatible forecast sources."
                )

            segment_end = min(
                finish,
                forecast.valid_until,
            )

            duration = segment_end - cursor

            microseconds = (
                duration.days * 86400000000
                + duration.seconds * 1000000
                + duration.microseconds
            )

            if microseconds <= 0:

                raise CarbonIntensityError(
                    "Invalid forecast segment duration."
                )

            weighted_total += (

                forecast.carbon_intensity_gco2e_per_kwh

                * Decimal(microseconds)
            )

            total_microseconds += microseconds

            selected.append(forecast)

            cursor = segment_end

        expected_microseconds = (
            candidate.estimated_runtime_seconds
            * 1000000
        )

        if total_microseconds != expected_microseconds:

            raise CarbonIntensityUnavailable(
                "Incomplete execution forecast coverage."
            )

        weighted_average = (

            weighted_total

            / Decimal(total_microseconds)
        )

    return ExecutionWindowForecast(

        weighted_carbon_intensity_gco2e_per_kwh=(
            weighted_average
        ),

        forecasts=tuple(selected),

        coverage_seconds=(
            candidate.estimated_runtime_seconds
        ),
    )


# ==================================================
# 5. WHEN SCHEDULING STRATEGY
# ==================================================

def select_when(
    workload: WorkloadConstraints,
    candidates: Iterable[ExecutionCandidate],
    forecasts: Iterable[CarbonIntensityForecast],
    as_of: datetime,
) -> WhenSelectionResult:

    """
    Recommend a feasible execution time.

    A delayed candidate can replace immediate execution
    only when both have complete, comparable forecasts
    and the delayed candidate has lower predicted
    time-weighted carbon intensity.
    """

    if not isinstance(
        workload,
        WorkloadConstraints,
    ):

        raise SchedulingConstraintError(
            "Invalid workload constraints."
        )

    as_of = require_timestamp(as_of)

    try:

        candidates = tuple(candidates)
        forecasts = tuple(forecasts)

    except TypeError as exc:

        raise SchedulingConstraintError(
            "Candidates and forecasts must be iterable."
        ) from exc

    seen_ids = set()
    seen_starts = set()

    reference = None

    for candidate in candidates:

        if not isinstance(
            candidate,
            ExecutionCandidate,
        ):

            raise SchedulingConstraintError(
                "Invalid execution candidate."
            )

        if candidate.candidate_id in seen_ids:

            raise SchedulingConstraintError(
                "Duplicate execution candidate ID."
            )

        if candidate.planned_start_at in seen_starts:

            raise SchedulingConstraintError(
                "Duplicate execution start time."
            )

        seen_ids.add(candidate.candidate_id)

        seen_starts.add(candidate.planned_start_at)

        if reference is None:

            reference = candidate

        else:

            if candidate.node != reference.node:

                raise SchedulingConstraintError(
                    "WHEN candidates must use "
                    "the same node snapshot."
                )

            if (
                candidate.execution_profile
                != reference.execution_profile
            ):

                raise SchedulingConstraintError(
                    "WHEN candidates must use "
                    "the same execution profile."
                )

            if (
                candidate.estimated_runtime_seconds
                != reference.estimated_runtime_seconds
            ):

                raise SchedulingConstraintError(
                    "WHEN candidates must use "
                    "the same estimated runtime."
                )

    if candidates and as_of not in seen_starts:

        raise SchedulingConstraintError(
            "WHEN requires an immediate "
            "execution reference candidate."
        )

    evaluations = []

    for candidate in sorted(

        candidates,

        key=lambda item: (
            item.planned_start_at,
            item.candidate_id,
        ),
    ):

        eligibility = evaluate_candidate(
            workload,
            candidate,
            as_of,
        )

        window = None

        if not eligibility.eligible:

            status = "candidate_ineligible"

        else:

            try:

                window = evaluate_window_forecast(
                    candidate,
                    forecasts,
                    as_of,
                )

                status = "complete"

            except CarbonIntensityUnavailable:

                status = (
                    "forecast_unavailable_or_incomplete"
                )

            except CarbonIntensityError:

                status = (
                    "forecast_invalid_or_conflicting"
                )

        evaluations.append(

            WhenCandidateEvaluation(

                candidate=candidate,

                eligibility=eligibility,

                window_forecast=window,

                forecast_status=status,
            )
        )

    immediate = next(

        (
            item
            for item in evaluations

            if item.candidate.planned_start_at == as_of
        ),

        None,
    )

    def result(selected, reason, optimized=False):

        return WhenSelectionResult(

            workload_id=workload.workload_id,

            evaluated_at=as_of,

            policy=WHEN_POLICY,

            evaluations=tuple(evaluations),

            immediate_candidate=immediate,

            recommended_candidate=selected,

            decision_reason=reason,

            forecast_optimized=optimized,
        )

    # Empty candidate collection.

    if not evaluations:

        return result(
            None,
            "no_execution_candidates",
        )

    # Do not recommend delay if immediate execution
    # is infeasible under the fixed-node contract.

    if immediate is None or not immediate.eligible:

        return result(
            None,
            "no_feasible_immediate_execution",
        )

    # Critical or delay-restricted workload.

    if (
        workload.criticality == "critical"
        or not workload.allow_delay
        or workload.deadline_at is None
    ):

        return result(
            immediate,
            "delay_not_permitted",
        )

    # No complete immediate forecast means there
    # is no defensible carbon comparison.

    if immediate.window_forecast is None:

        return result(
            immediate,
            "immediate_forecast_unavailable",
        )

    # Compare only complete forecasts with the same
    # source and methodology as the reference window.

    comparable = [

        item

        for item in evaluations

        if item.eligible

        and item.window_forecast is not None

        and (
            item.window_forecast.comparison_key
            == immediate.window_forecast.comparison_key
        )
    ]

    best = min(

        comparable,

        key=lambda item: (

            item.carbon_intensity,

            item.candidate.planned_start_at,

            item.candidate.candidate_id,
        ),
    )

    # Equal carbon intensity never justifies delay.

    if best.carbon_intensity >= immediate.carbon_intensity:

        return result(
            immediate,
            "no_lower_carbon_execution_window",
        )

    return result(

        best,

        "lower_predicted_carbon_execution_window",

        optimized=True,
    )


# CNCIE experimental point-forecast readiness bridge.
# Does not convert point predictions into hourly forecasts.

def cncie_when_readiness(live):

    import math

    blockers = [
        "prospective_forecast_not_qualified",
        "provider_publication_times_unverified",
        "point_prediction_not_hourly_interval",
        "consumption_lifecycle_co2e_basis_unverified",
        "complete_comparable_execution_windows_missing"
    ]

    point = None

    safe_flags = (
        live.get("research_only") is True
        and live.get("live_forecast_qualified") is False
        and live.get("scheduler_eligible") is False
        and live.get("execution_authorized") is False
    )

    latest = live.get("latest_forecast") or {}

    predicted = latest.get("predicted")

    valid_point = (
        type(predicted) in (int, float)
        and math.isfinite(predicted)
        and 0 <= predicted <= 10000
        and isinstance(latest.get("target"), str)
        and isinstance(latest.get("issued_at"), str)
    )

    if (
        safe_flags
        and live.get("available") is True
        and live.get("status") == "EXPERIMENTAL_FORECAST"
        and live.get("region") == "IN-TN"
        and live.get("unit") == "gCO2/kWh"
        and latest.get("expired") is False
        and valid_point
    ):

        point = {
            "region": "IN-TN",
            "predicted_intensity": predicted,
            "unit": "gCO2/kWh",
            "target": latest["target"],
            "issued_at": latest["issued_at"],
            "signal_type": "experimental_point_prediction"
        }

    else:
        blockers.insert(
            0,
            "fresh_valid_research_point_unavailable"
        )

    if not safe_flags:
        blockers.insert(0, "unsafe_or_missing_governance_flags")

    return {
        "policy": "cncie_when_readiness_v1",
        "status": (
            "POINT_AVAILABLE_BUT_BLOCKED"
            if point is not None
            else "FORECAST_UNAVAILABLE_OR_UNSAFE"
        ),
        "experimental_point": point,
        "qualified_forecast_count": 0,
        "blockers": blockers,
        "recommended_start_at": None,
        "forecast_optimized": False,
        "research_only": True,
        "live_forecast_qualified": False,
        "scheduler_eligible": False,
        "execution_authorized": False
    }
