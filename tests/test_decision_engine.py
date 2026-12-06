
"""
CarbonFlow-Edge decision operating mode tests.

All scheduling candidates and forecasts are
synthetic fixtures.

No actual workloads or hardware are modified.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.scheduling_constraints import (
    ExecutionCandidate,
    SchedulingConstraintError,
    SchedulingNode,
    WorkloadConstraints,
)

from backend.app.services.which_scheduler import (
    ProfileEnergyEstimate,
    WhichProfileOption,
)

from backend.app.services.decision_engine import (
    DECISION_POLICY,
    DecisionMode,
    EnforcementDisabledError,
    evaluate_decision,
)


KEY = "equivalent-decision-workload"

PROFILE = "sim-cpu"


# ==================================================
# 1. TEST ENVIRONMENT
# ==================================================

@pytest.fixture
def env():

    now = datetime(
        2026, 11, 25, 9, 30,
        tzinfo=timezone.utc,
    )

    workload = WorkloadConstraints(
        workload_id="decision-test-workload",
        criticality="flexible",
        cpu_millicores=250,
        memory_mib=64,
        allow_delay=True,
        allowed_execution_profiles={PROFILE},
        deadline_at=now + timedelta(hours=3),
    )

    node = SchedulingNode(
        node_name="synthetic-node",
        region="IN-SO",
        ready=True,
        available_cpu_millicores=2000,
        available_memory_mib=4096,
        supported_execution_profiles={PROFILE},
    )

    energy = ProfileEnergyEstimate(
        estimated_energy_joules=Decimal("120"),
        energy_scope="whole_device",
        source="synthetic_energy_model",
        method="synthetic_estimate",
    )

    def option(identifier, delay):

        return WhichProfileOption(

            candidate=ExecutionCandidate(
                candidate_id=identifier,
                node=node,
                execution_profile=PROFILE,
                planned_start_at=(
                    now + timedelta(hours=delay)
                ),
                estimated_runtime_seconds=60,
            ),

            equivalence_key=KEY,

            energy_estimate=energy,
        )

    immediate = option("immediate", 0)

    delayed = option("delayed", 1)

    forecasts = []

    for hour, intensity in [
        (9, 600),
        (10, 300),
    ]:

        start = now.replace(
            hour=hour,
            minute=0,
        )

        forecasts.append(

            CarbonIntensityForecast(
                region="IN-SO",
                source="synthetic_forecast",
                carbon_intensity_gco2e_per_kwh=(
                    Decimal(str(intensity))
                ),
                issued_at=now.replace(
                    hour=8,
                    minute=0,
                ),
                valid_from=start,
                valid_until=start + timedelta(hours=1),
                forecast_method="provider_forecast",
            )
        )

    return SimpleNamespace(
        now=now,
        workload=workload,
        immediate=immediate,
        delayed=delayed,
        options=[immediate, delayed],
        forecasts=forecasts,
    )


def resolve(
    env,
    *,
    options=None,
    forecasts=None,
    workload=None,
    **kwargs,
):

    return evaluate_decision(

        workload=(
            env.workload
            if workload is None
            else workload
        ),

        options=(
            env.options
            if options is None
            else options
        ),

        forecasts=(
            env.forecasts
            if forecasts is None
            else forecasts
        ),

        as_of=env.now,

        workload_equivalence_key=KEY,

        **kwargs,
    )


# ==================================================
# 2. DEFAULT OBSERVE MODE
# ==================================================

def test_default_observe_mode(env):

    result = resolve(env)

    assert result.mode == DecisionMode.OBSERVE

    assert result.policy == DECISION_POLICY

    assert result.decision_status == "observed"

    assert result.workload_id == env.workload.workload_id

    assert result.evaluated_at == env.now

    assert result.recommendation is None

    assert result.recommendation_available is False

    assert result.review_required is False

    assert result.execution_authorized is False

    assert result.automatic_actions_enabled is False

    assert result.workload_mutation_authorized is False


def test_observe_preserves_shadow_optimization(env):

    result = resolve(
        env,
        mode="observe",
    )

    assert result.shadow_result_available is True

    assert result.shadow_candidate.option == env.delayed

    assert result.reference_candidate.option == env.immediate

    assert result.shadow_carbon_optimized is True

    assert result.shadow_predicted_reduction_percent == (
        Decimal("50")
    )

    assert result.recommendation is None

    assert (
        result.recommendation_predicted_reduction_percent
        is None
    )


# ==================================================
# 3. ADVISE MODE
# ==================================================

def test_advise_publishes_recommendation(env):

    result = resolve(
        env,
        mode=DecisionMode.ADVISE,
    )

    assert result.mode == DecisionMode.ADVISE

    assert result.decision_status == (
        "carbon_recommendation"
    )

    assert result.recommendation_available is True

    assert result.recommendation.option == env.delayed

    assert result.review_required is True

    assert (
        result.recommendation_predicted_reduction_percent
        == Decimal("50")
    )

    assert result.decision_reason == (
        "lower_predicted_carbon_execution_candidate"
    )

    assert result.execution_authorized is False

    assert result.workload_mutation_authorized is False

    assert result.automatic_actions_enabled is False


def test_modes_share_same_scheduler_evaluation(env):

    observe = resolve(
        env,
        mode="observe",
    )

    advise = resolve(
        env,
        mode="advise",
    )

    assert observe.evaluation == advise.evaluation

    assert observe.shadow_candidate == advise.recommendation

    assert observe.recommendation is None


# ==================================================
# 4. INVALID OPERATING MODES
# ==================================================

@pytest.mark.parametrize(
    "mode",
    [
        None,
        True,
        "",
        "ADVISE",
        "unknown",
    ],
)
def test_invalid_mode_rejected(env, mode):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            env,
            mode=mode,
        )


# ==================================================
# 5. ENFORCEMENT PROTECTION
# ==================================================

@pytest.mark.parametrize(
    "mode",
    [
        "enforce",
        DecisionMode.ENFORCE,
    ],
)
def test_enforcement_disabled_before_evaluation(
    env, mode
):

    def forbidden_options():

        pytest.fail(
            "Enforce must not evaluate candidates."
        )

        yield env.immediate

    with pytest.raises(
        EnforcementDisabledError,
        match="Enforce mode is disabled",
    ):

        resolve(
            env,
            mode=mode,
            options=forbidden_options(),
        )


# ==================================================
# 6. UNAVAILABLE DECISIONS
# ==================================================

@pytest.mark.parametrize(
    "mode",
    ["observe", "advise"],
)
def test_no_available_candidate(env, mode):

    result = resolve(
        env,
        options=[],
        mode=mode,
    )

    assert result.decision_status == "unavailable"

    assert result.reference_candidate is None

    assert result.shadow_candidate is None

    assert result.recommendation is None

    assert result.recommendation_available is False

    assert result.shadow_result_available is False

    assert result.review_required is False

    assert result.execution_authorized is False


# ==================================================
# 7. FORECAST OUTAGE PROTECTION
# ==================================================

def test_advise_performance_fallback(env):

    result = resolve(
        env,
        mode="advise",
        forecasts=[],
    )

    assert result.recommendation.option == env.immediate

    assert result.decision_status == (
        "reference_recommendation"
    )

    assert result.shadow_carbon_optimized is False

    assert result.decision_reason == (
        "carbon_evidence_incomplete"
    )

    assert (
        result.recommendation_predicted_reduction_percent
        is None
    )

    assert result.execution_authorized is False


# ==================================================
# 8. CRITICAL WORKLOAD PROTECTION
# ==================================================

def test_critical_workload_remains_immediate(env):

    critical = replace(
        env.workload,
        criticality="critical",
    )

    result = resolve(
        env,
        mode="advise",
        workload=critical,
    )

    assert result.recommendation.option == env.immediate

    assert result.shadow_carbon_optimized is False

    assert result.decision_reason == (
        "critical_workload_performance_first"
    )

    assert result.evaluation.rejected_count == 1

    assert result.execution_authorized is False


# ==================================================
# 9. MINIMUM IMPROVEMENT POLICY
# ==================================================

def test_minimum_improvement_preserved(env):

    result = resolve(
        env,
        mode="advise",
        minimum_improvement_percent="60",
    )

    assert result.recommendation.option == env.immediate

    assert result.decision_reason == (
        "predicted_improvement_below_threshold"
    )

    assert result.evaluation.minimum_improvement_percent == (
        Decimal("60")
    )

    assert result.shadow_carbon_optimized is False


# ==================================================
# 10. DELAY PERMISSION
# ==================================================

def test_delay_permission_preserved(env):

    restricted = replace(
        env.workload,
        allow_delay=False,
    )

    result = resolve(
        env,
        mode="advise",
        workload=restricted,
    )

    assert result.recommendation.option == env.immediate

    assert result.evaluation.rejected_count == 1

    assert result.execution_authorized is False


# ==================================================
# 11. VALIDATION ERRORS PROPAGATE
# ==================================================

def test_invalid_threshold_propagates(env):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            env,
            mode="observe",
            minimum_improvement_percent="-1",
        )


# ==================================================
# 12. DETERMINISTIC DECISION
# ==================================================

def test_input_order_independent(env):

    first = resolve(
        env,
        mode="advise",
    )

    second = resolve(
        env,
        mode="advise",
        options=reversed(env.options),
        forecasts=reversed(env.forecasts),
    )

    assert first == second


# ==================================================
# 13. MISSING IMMEDIATE REFERENCE
# ==================================================

def test_missing_immediate_reference(env):

    result = resolve(
        env,
        mode="advise",
        options=[env.delayed],
    )

    assert result.decision_status == "unavailable"

    assert result.recommendation is None

    assert result.decision_reason == (
        "no_feasible_immediate_reference"
    )

    assert result.execution_authorized is False
