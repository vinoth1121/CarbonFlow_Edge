
"""
CarbonFlow-Edge unified scheduler tests.

All workloads, nodes, forecasts and energy
estimates are synthetic fixtures.

No external APIs, production databases or
Kubernetes workloads are accessed.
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

from backend.app.services.unified_scheduler import (
    UNIFIED_POLICY,
    select_unified,
)


KEY = "equivalent-test-workload"

CPU = "sim-cpu"
GPU = "sim-gpu"


# ==================================================
# 1. SHARED TEST ENVIRONMENT
# ==================================================

@pytest.fixture
def env():

    now = datetime(
        2026, 11, 25, 9, 30,
        tzinfo=timezone.utc,
    )

    workload = WorkloadConstraints(
        workload_id="unified-test-workload",
        criticality="flexible",
        cpu_millicores=250,
        memory_mib=64,
        allow_delay=True,
        allowed_execution_profiles={CPU, GPU},
        deadline_at=now + timedelta(hours=3),
    )

    node_a = SchedulingNode(
        node_name="sim-node-a",
        region="IN-SO",
        ready=True,
        available_cpu_millicores=2000,
        available_memory_mib=4096,
        supported_execution_profiles={CPU},
    )

    node_b = SchedulingNode(
        node_name="sim-node-b",
        region="IN-SO",
        ready=True,
        available_cpu_millicores=2000,
        available_memory_mib=4096,
        supported_execution_profiles={GPU},
    )

    def option(
        identifier,
        node,
        profile,
        runtime,
        energy,
        delay=0,
    ):

        return WhichProfileOption(

            candidate=ExecutionCandidate(
                candidate_id=identifier,
                node=node,
                execution_profile=profile,
                planned_start_at=(
                    now + timedelta(hours=delay)
                ),
                estimated_runtime_seconds=runtime,
            ),

            equivalence_key=KEY,

            energy_estimate=ProfileEnergyEstimate(
                estimated_energy_joules=energy,
                energy_scope="whole_device",
                source="synthetic_energy_model",
                method="synthetic_estimate",
            ),
        )

    def forecast(
        hour,
        intensity,
        region="IN-SO",
        source="synthetic_forecast",
    ):

        start = now.replace(
            hour=hour,
            minute=0,
        )

        return CarbonIntensityForecast(
            region=region,
            source=source,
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

    cpu = option(
        "cpu-now", node_a, CPU, 60, "120"
    )

    gpu = option(
        "gpu-now", node_b, GPU, 90, "60"
    )

    later = option(
        "gpu-later", node_b, GPU, 90, "60", 1
    )

    forecasts = [
        forecast(9, 600),
        forecast(10, 300),
    ]

    return SimpleNamespace(
        now=now,
        workload=workload,
        cpu=cpu,
        gpu=gpu,
        later=later,
        options=[cpu, gpu, later],
        forecasts=forecasts,
        forecast=forecast,
    )


def resolve(
    env,
    *,
    options=None,
    forecasts=None,
    workload=None,
    threshold="5",
):

    return select_unified(

        env.workload if workload is None else workload,

        env.options if options is None else options,

        env.forecasts if forecasts is None else forecasts,

        env.now,

        workload_equivalence_key=KEY,

        minimum_improvement_percent=threshold,
    )


# ==================================================
# 2. JOINT CARBON-AWARE SELECTION
# ==================================================

def test_joint_selection(env):

    result = resolve(env)

    assert result.available is True
    assert result.policy == UNIFIED_POLICY
    assert result.eligible_count == 3
    assert result.rejected_count == 0
    assert result.scored_count == 3

    assert result.performance_reference.option == env.cpu
    assert result.recommended_candidate.option == env.later

    assert (
        result.performance_reference
        .predicted_emissions_gco2e
        == Decimal("0.020")
    )

    assert (
        result.recommended_candidate
        .predicted_emissions_gco2e
        == Decimal("0.005")
    )

    assert result.predicted_reduction_percent == Decimal("75")

    assert result.carbon_comparison_available is True
    assert result.carbon_optimized is True
    assert result.execution_authorized is False


# ==================================================
# 3. CRITICALITY AND DEADLINES
# ==================================================

def test_critical_workload_performance_first(env):

    result = resolve(
        env,
        workload=replace(
            env.workload,
            criticality="critical",
        ),
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.carbon_optimized is False
    assert result.rejected_count == 1

    assert result.decision_reason == (
        "critical_workload_performance_first"
    )


def test_delay_not_permitted(env):

    result = resolve(
        env,
        workload=replace(
            env.workload,
            allow_delay=False,
        ),
    )

    assert result.recommended_candidate.option == env.gpu
    assert result.predicted_reduction_percent == Decimal("50")
    assert result.rejected_count == 1


def test_deadline_protection(env):

    result = resolve(
        env,
        workload=replace(
            env.workload,
            deadline_at=env.now + timedelta(seconds=75),
        ),
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.rejected_count == 2
    assert result.carbon_optimized is False


# ==================================================
# 4. FORECAST AVAILABILITY
# ==================================================

def test_no_forecasts(env):

    result = resolve(
        env,
        forecasts=[],
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.scored_count == 0
    assert result.carbon_optimized is False

    assert result.decision_reason == (
        "carbon_evidence_incomplete"
    )


def test_partial_forecasts(env):

    result = resolve(
        env,
        forecasts=env.forecasts[:1],
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.scored_count == 2
    assert result.carbon_comparison_available is False


# ==================================================
# 5. ENERGY EVIDENCE PROTECTION
# ==================================================

def test_missing_energy_estimate(env):

    missing = replace(
        env.gpu,
        energy_estimate=None,
    )

    result = resolve(
        env,
        options=[env.cpu, missing, env.later],
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.carbon_optimized is False

    assert result.decision_reason == (
        "carbon_evidence_incomplete"
    )


def test_incompatible_energy_scope(env):

    incompatible = replace(
        env.gpu,
        energy_estimate=replace(
            env.gpu.energy_estimate,
            energy_scope="attributed_cpu_package",
        ),
    )

    result = resolve(
        env,
        options=[env.cpu, incompatible],
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.carbon_comparison_available is False

    assert any(
        item.score_status == "whole_device_energy_required"
        for item in result.evaluations
    )


@pytest.mark.parametrize(
    "field",
    ["source", "method"],
)
def test_energy_provenance_mismatch(env, field):

    incompatible = replace(
        env.gpu,
        energy_estimate=replace(
            env.gpu.energy_estimate,
            **{field: "incompatible"},
        ),
    )

    result = resolve(
        env,
        options=[env.cpu, incompatible],
    )

    assert result.recommended_candidate.option == env.cpu

    assert result.decision_reason == (
        "carbon_evidence_not_comparable"
    )


def test_forecast_provenance_mismatch(env):

    result = resolve(
        env,
        forecasts=[
            env.forecast(9, 600),
            env.forecast(
                10, 300,
                source="different-forecast-source",
            ),
        ],
    )

    assert result.recommended_candidate.option == env.cpu

    assert result.decision_reason == (
        "carbon_evidence_not_comparable"
    )


# ==================================================
# 6. WORKLOAD EQUIVALENCE
# ==================================================

def test_unconfirmed_equivalence(env):

    invalid = replace(
        env.later,
        equivalence_key=None,
    )

    result = resolve(
        env,
        options=[env.cpu, env.gpu, invalid],
    )

    assert result.recommended_candidate.option == env.gpu
    assert result.rejected_count == 1

    rejected = next(
        item for item in result.evaluations
        if not item.eligible
    )

    assert rejected.rejection_reasons == (
        "workload_equivalence_not_confirmed",
    )


# ==================================================
# 7. ZERO AND EQUAL EMISSIONS
# ==================================================

def test_zero_reference_emissions(env):

    result = resolve(
        env,
        forecasts=[
            env.forecast(9, 0),
            env.forecast(10, 300),
        ],
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.carbon_optimized is False
    assert result.predicted_reduction_percent is None


def test_equal_emissions_prefers_reference(env):

    gpu = replace(
        env.gpu,
        energy_estimate=env.cpu.energy_estimate,
    )

    result = resolve(
        env,
        options=[env.cpu, gpu],
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.carbon_comparison_available is True
    assert result.carbon_optimized is False


# ==================================================
# 8. MINIMUM IMPROVEMENT THRESHOLD
# ==================================================

def test_improvement_below_threshold(env):

    result = resolve(
        env,
        threshold="76",
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.carbon_comparison_available is True
    assert result.carbon_optimized is False

    assert result.decision_reason == (
        "predicted_improvement_below_threshold"
    )


def test_exact_improvement_threshold(env):

    result = resolve(
        env,
        threshold="75",
    )

    assert result.recommended_candidate.option == env.later
    assert result.carbon_optimized is True

    assert result.predicted_reduction_percent == Decimal("75")


# ==================================================
# 9. UNAVAILABLE CANDIDATES
# ==================================================

def test_no_immediate_reference(env):

    result = resolve(
        env,
        options=[env.later],
    )

    assert result.available is False

    assert result.decision_reason == (
        "no_feasible_immediate_reference"
    )


def test_empty_candidates(env):

    result = resolve(
        env,
        options=[],
    )

    assert result.available is False

    assert result.decision_reason == (
        "no_execution_candidates"
    )


def test_all_candidates_rejected(env):

    result = resolve(
        env,
        workload=replace(
            env.workload,
            cpu_millicores=4000,
        ),
    )

    assert result.available is False
    assert result.rejected_count == 3
    assert result.execution_authorized is False

    assert result.decision_reason == (
        "no_eligible_execution_candidates"
    )


def test_single_candidate(env):

    result = resolve(
        env,
        options=[env.cpu],
    )

    assert result.recommended_candidate.option == env.cpu
    assert result.carbon_optimized is False

    assert result.decision_reason == (
        "only_one_eligible_execution_candidate"
    )


# ==================================================
# 10. DUPLICATE CANDIDATE PROTECTION
# ==================================================

def test_duplicate_candidate_id(env):

    duplicate = replace(
        env.gpu,
        candidate=replace(
            env.gpu.candidate,
            candidate_id=env.cpu.candidate.candidate_id,
        ),
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="Duplicate execution candidate ID",
    ):

        resolve(
            env,
            options=[env.cpu, duplicate],
        )


def test_duplicate_joint_combination(env):

    duplicate = replace(
        env.cpu,
        candidate=replace(
            env.cpu.candidate,
            candidate_id="duplicate-combination",
        ),
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="Duplicate joint execution combination",
    ):

        resolve(
            env,
            options=[env.cpu, duplicate],
        )


def test_inconsistent_node_snapshot(env):

    changed = replace(
        env.later,
        candidate=replace(
            env.later.candidate,
            node=replace(
                env.later.candidate.node,
                available_cpu_millicores=3000,
            ),
        ),
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="Inconsistent node snapshot",
    ):

        resolve(
            env,
            options=[env.gpu, changed],
        )


# ==================================================
# 11. DETERMINISTIC SELECTION
# ==================================================

def test_input_order_independent(env):

    first = resolve(env)

    second = resolve(
        env,
        options=reversed(env.options),
        forecasts=reversed(env.forecasts),
    )

    assert first == second


# ==================================================
# 12. INVALID INPUTS
# ==================================================

@pytest.mark.parametrize(
    "threshold",
    [
        "-1",
        "101",
        "NaN",
        "Infinity",
        True,
        1.5,
    ],
)
def test_invalid_threshold(env, threshold):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            env,
            threshold=threshold,
        )


@pytest.mark.parametrize(
    "options",
    [
        None,
        [None],
        [{"candidate": "fake"}],
    ],
)
def test_invalid_options(env, options):

    with pytest.raises(SchedulingConstraintError):

        select_unified(
            env.workload,
            options,
            env.forecasts,
            env.now,
            workload_equivalence_key=KEY,
        )


# ==================================================
# 13. CROSS-REGION CARBON COMPARISON
# ==================================================

def test_cross_region_selection(env):

    northern_node = replace(
        env.gpu.candidate.node,
        region="IN-NO",
    )

    northern_gpu = replace(
        env.gpu,
        candidate=replace(
            env.gpu.candidate,
            node=northern_node,
        ),
    )

    result = resolve(
        env,
        options=[env.cpu, northern_gpu],
        forecasts=[
            env.forecast(9, 600, region="IN-SO"),
            env.forecast(9, 200, region="IN-NO"),
        ],
    )

    assert result.recommended_candidate.option == northern_gpu

    assert (
        result.recommended_candidate.candidate.node.region
        == "IN-NO"
    )

    assert result.carbon_optimized is True
    assert result.execution_authorized is False


def test_invalid_workload(env):

    with pytest.raises(SchedulingConstraintError):

        select_unified(
            None,
            env.options,
            env.forecasts,
            env.now,
            workload_equivalence_key=KEY,
        )
