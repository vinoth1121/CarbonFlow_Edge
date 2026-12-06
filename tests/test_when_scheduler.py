
"""
CarbonFlow-Edge WHEN scheduler automated tests.

All workloads, forecasts and runtime estimates
are synthetic fixtures.

No external services, production database or
Kubernetes resources are accessed.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.app.services.scheduling_constraints import (
    WorkloadConstraints,
    SchedulingNode,
    ExecutionCandidate,
    SchedulingConstraintError,
)

from backend.app.services.carbon_intensity import (
    CarbonIntensityUnavailable,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.when_scheduler import (
    WHEN_POLICY,
    evaluate_window_forecast,
    select_when,
)


PROFILE = "energy-benchmark"


# ==================================================
# 1. TEST FIXTURES
# ==================================================

@pytest.fixture
def as_of():

    return datetime(
        2026, 11, 25, 9, 30,
        tzinfo=timezone.utc,
    )


@pytest.fixture
def workload(as_of):

    return WorkloadConstraints(
        workload_id="when-test-workload",
        criticality="flexible",
        cpu_millicores=250,
        memory_mib=64,
        allow_delay=True,
        allowed_execution_profiles={PROFILE},
        deadline_at=as_of + timedelta(hours=4),
    )


@pytest.fixture
def immediate(as_of):

    node = SchedulingNode(
        node_name="synthetic-node",
        region="IN-SO",
        ready=True,
        available_cpu_millicores=1000,
        available_memory_mib=1024,
        supported_execution_profiles={PROFILE},
    )

    return ExecutionCandidate(
        candidate_id="immediate",
        node=node,
        execution_profile=PROFILE,
        planned_start_at=as_of,
        estimated_runtime_seconds=1800,
    )


@pytest.fixture
def delayed(immediate):

    return replace(
        immediate,
        candidate_id="delayed",
        planned_start_at=(
            immediate.planned_start_at
            + timedelta(hours=1)
        ),
    )


@pytest.fixture
def make_forecast(as_of):

    def create(hour, intensity, source="synthetic_forecast"):

        start = as_of.replace(
            hour=hour,
            minute=0,
            second=0,
            microsecond=0,
        )

        return CarbonIntensityForecast(
            region="IN-SO",
            source=source,
            carbon_intensity_gco2e_per_kwh=(
                Decimal(str(intensity))
            ),
            issued_at=as_of.replace(
                hour=8,
                minute=0,
            ),
            valid_from=start,
            valid_until=start + timedelta(hours=1),
            forecast_method="provider_forecast",
        )

    return create


@pytest.fixture
def forecasts(make_forecast):

    return [
        make_forecast(9, 600),
        make_forecast(10, 300),
        make_forecast(11, 100),
    ]


# ==================================================
# 2. LOWER-CARBON EXECUTION WINDOW
# ==================================================

def test_lower_carbon_window_selected(
    workload, immediate, delayed, forecasts, as_of
):

    result = select_when(
        workload,
        [immediate, delayed],
        forecasts,
        as_of,
    )

    assert result.available is True
    assert result.policy == WHEN_POLICY
    assert result.eligible_count == 2
    assert result.rejected_count == 0

    assert result.recommended_candidate.candidate == delayed

    assert result.recommended_candidate.carbon_intensity == (
        Decimal("300")
    )

    assert result.predicted_intensity_reduction_percent == (
        Decimal("50")
    )

    assert result.forecast_optimized is True
    assert result.execution_authorized is False

    assert result.decision_reason == (
        "lower_predicted_carbon_execution_window"
    )


# ==================================================
# 3. DELAY RESTRICTIONS
# ==================================================

@pytest.mark.parametrize(
    "changes,reason",
    [
        (
            {"criticality": "critical"},
            "critical_workload_cannot_be_delayed",
        ),
        (
            {"allow_delay": False},
            "workload_delay_not_permitted",
        ),
        (
            {"deadline_at": None},
            "delayed_execution_requires_deadline",
        ),
    ],
)
def test_delay_restrictions(
    workload, immediate, delayed, forecasts,
    as_of, changes, reason,
):

    restricted = replace(workload, **changes)

    result = select_when(
        restricted,
        [immediate, delayed],
        forecasts,
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate
    assert result.forecast_optimized is False

    assert result.evaluations[1].rejection_reasons == (
        reason,
    )


# ==================================================
# 4. DEADLINE PROTECTION
# ==================================================

def test_deadline_protection(
    workload, immediate, delayed, forecasts, as_of
):

    restricted = replace(
        workload,
        deadline_at=as_of + timedelta(minutes=45),
    )

    result = select_when(
        restricted,
        [immediate, delayed],
        forecasts,
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate

    assert result.evaluations[1].rejection_reasons == (
        "estimated_completion_exceeds_deadline",
    )


# ==================================================
# 5. MISSING IMMEDIATE FORECAST
# ==================================================

def test_missing_immediate_forecast(
    workload, immediate, delayed, forecasts, as_of
):

    result = select_when(
        workload,
        [immediate, delayed],
        forecasts[1:],
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate
    assert result.forecast_optimized is False

    assert result.decision_reason == (
        "immediate_forecast_unavailable"
    )


# ==================================================
# 6. ALL FORECASTS UNAVAILABLE
# ==================================================

def test_no_forecasts(
    workload, immediate, delayed, as_of
):

    result = select_when(
        workload,
        [immediate, delayed],
        [],
        as_of,
    )

    assert result.available is True
    assert result.recommended_candidate.candidate == immediate
    assert result.recommended_candidate.carbon_intensity is None

    assert result.predicted_intensity_reduction_percent is None


# ==================================================
# 7. INCOMPLETE DELAYED EXECUTION WINDOW
# ==================================================

def test_incomplete_delayed_forecast(
    workload, immediate, delayed, forecasts, as_of
):

    immediate = replace(
        immediate,
        estimated_runtime_seconds=3600,
    )

    delayed = replace(
        delayed,
        estimated_runtime_seconds=3600,
    )

    result = select_when(
        workload,
        [immediate, delayed],
        forecasts[:2],
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate

    assert result.evaluations[1].forecast_status == (
        "forecast_unavailable_or_incomplete"
    )


# ==================================================
# 8. MULTI-HOUR WEIGHTED CARBON INTENSITY
# ==================================================

def test_weighted_forecast(
    immediate, forecasts, as_of
):

    candidate = replace(
        immediate,
        estimated_runtime_seconds=7200,
    )

    result = evaluate_window_forecast(
        candidate,
        forecasts,
        as_of,
    )

    assert result.coverage_seconds == 7200

    assert len(result.forecasts) == 3

    assert result.weighted_carbon_intensity_gco2e_per_kwh == (
        Decimal("325")
    )


# ==================================================
# 9. EQUAL CARBON INTENSITY
# ==================================================

def test_equal_intensity_prefers_immediate(
    workload, immediate, delayed,
    make_forecast, as_of,
):

    result = select_when(
        workload,
        [delayed, immediate],
        [
            make_forecast(9, 300),
            make_forecast(10, 300),
        ],
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate

    assert result.forecast_optimized is False


# ==================================================
# 10. INCOMPATIBLE FORECAST SOURCES
# ==================================================

def test_different_sources_not_compared(
    workload, immediate, delayed,
    make_forecast, as_of,
):

    result = select_when(
        workload,
        [immediate, delayed],
        [
            make_forecast(9, 600, "source-a"),
            make_forecast(10, 100, "source-b"),
        ],
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate

    assert result.forecast_optimized is False


def test_mixed_sources_inside_execution_window(
    workload, immediate,
    make_forecast, as_of,
):

    immediate = replace(
        immediate,
        estimated_runtime_seconds=3600,
    )

    result = select_when(
        workload,
        [immediate],
        [
            make_forecast(9, 600, "source-a"),
            make_forecast(10, 100, "source-b"),
        ],
        as_of,
    )

    assert result.recommended_candidate.window_forecast is None

    assert result.evaluations[0].forecast_status == (
        "forecast_invalid_or_conflicting"
    )


# ==================================================
# 11. FUTURE-INFORMATION LEAKAGE
# ==================================================

def test_future_issued_forecast_rejected(
    workload, immediate, delayed, forecasts, as_of
):

    future = replace(
        forecasts[1],
        issued_at=as_of + timedelta(minutes=15),
    )

    result = select_when(
        workload,
        [immediate, delayed],
        [forecasts[0], future],
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate

    assert result.evaluations[1].window_forecast is None


# ==================================================
# 12. STALE FORECAST
# ==================================================

def test_stale_forecast_rejected(
    workload, immediate, delayed, forecasts, as_of
):

    stale = replace(
        forecasts[1],
        issued_at=as_of - timedelta(hours=7),
    )

    result = select_when(
        workload,
        [immediate, delayed],
        [forecasts[0], stale],
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate

    assert result.evaluations[1].forecast_status == (
        "forecast_unavailable_or_incomplete"
    )


# ==================================================
# 13. CONFLICTING FORECASTS
# ==================================================

def test_conflicting_forecasts_rejected(
    workload, immediate, delayed, forecasts, as_of
):

    conflicting = replace(
        forecasts[1],
        carbon_intensity_gco2e_per_kwh=Decimal("100"),
    )

    result = select_when(
        workload,
        [immediate, delayed],
        [*forecasts, conflicting],
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate

    assert result.evaluations[1].forecast_status == (
        "forecast_invalid_or_conflicting"
    )


# ==================================================
# 14. NO FEASIBLE EXECUTION
# ==================================================

def test_all_candidates_rejected(
    workload, immediate, delayed, forecasts, as_of
):

    offline = replace(
        immediate.node,
        ready=False,
    )

    result = select_when(
        workload,
        [
            replace(immediate, node=offline),
            replace(delayed, node=offline),
        ],
        forecasts,
        as_of,
    )

    assert result.available is False
    assert result.rejected_count == 2
    assert result.recommended_candidate is None
    assert result.execution_authorized is False


# ==================================================
# 15. EMPTY CANDIDATES
# ==================================================

def test_empty_candidates(workload, as_of):

    result = select_when(
        workload,
        [],
        [],
        as_of,
    )

    assert result.available is False

    assert result.decision_reason == (
        "no_execution_candidates"
    )


# ==================================================
# 16. IMMEDIATE REFERENCE REQUIRED
# ==================================================

def test_missing_immediate_reference(
    workload, delayed, forecasts, as_of
):

    with pytest.raises(
        SchedulingConstraintError,
        match="immediate execution reference",
    ):

        select_when(
            workload,
            [delayed],
            forecasts,
            as_of,
        )


# ==================================================
# 17. DUPLICATE IDENTITIES
# ==================================================

def test_duplicate_candidate_id(
    workload, immediate, delayed, forecasts, as_of
):

    duplicate = replace(
        delayed,
        candidate_id=immediate.candidate_id,
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="Duplicate execution candidate ID",
    ):

        select_when(
            workload,
            [immediate, duplicate],
            forecasts,
            as_of,
        )


def test_duplicate_start_time(
    workload, immediate, delayed, forecasts, as_of
):

    duplicate = replace(
        delayed,
        planned_start_at=as_of,
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="Duplicate execution start time",
    ):

        select_when(
            workload,
            [immediate, duplicate],
            forecasts,
            as_of,
        )


# ==================================================
# 18. WHERE / WHEN / WHICH SEPARATION
# ==================================================

@pytest.mark.parametrize(
    "field",
    [
        "node",
        "execution_profile",
        "estimated_runtime_seconds",
    ],
)
def test_mixed_candidate_configuration(
    workload, immediate, delayed, forecasts,
    as_of, field,
):

    values = {
        "node": replace(
            delayed.node,
            node_name="different-node",
        ),
        "execution_profile": "smoke",
        "estimated_runtime_seconds": 900,
    }

    different = replace(
        delayed,
        **{field: values[field]},
    )

    with pytest.raises(SchedulingConstraintError):

        select_when(
            workload,
            [immediate, different],
            forecasts,
            as_of,
        )


# ==================================================
# 19. DETERMINISTIC SELECTION
# ==================================================

def test_input_order_independence(
    workload, immediate, delayed, forecasts, as_of
):

    first = select_when(
        workload,
        [immediate, delayed],
        forecasts,
        as_of,
    )

    second = select_when(
        workload,
        iter([delayed, immediate]),
        reversed(forecasts),
        as_of,
    )

    assert first == second


# ==================================================
# 20. FORECAST HORIZON PROTECTION
# ==================================================

def test_execution_exceeds_forecast_horizon(
    immediate, forecasts, as_of
):

    long_running = replace(
        immediate,
        estimated_runtime_seconds=90000,
    )

    with pytest.raises(
        CarbonIntensityUnavailable,
        match="forecast horizon",
    ):

        evaluate_window_forecast(
            long_running,
            forecasts,
            as_of,
        )


# ==================================================
# 21. ZERO INTENSITY PROTECTION
# ==================================================

def test_zero_intensity_reference(
    workload, immediate, delayed,
    make_forecast, as_of,
):

    result = select_when(
        workload,
        [immediate, delayed],
        [
            make_forecast(9, 0),
            make_forecast(10, 100),
        ],
        as_of,
    )

    assert result.recommended_candidate.candidate == immediate

    assert result.forecast_optimized is False

    assert result.predicted_intensity_reduction_percent is None
