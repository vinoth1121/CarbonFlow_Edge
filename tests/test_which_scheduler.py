
"""
CarbonFlow-Edge WHICH scheduling tests.

All execution profiles, energy estimates and node
capabilities are synthetic test fixtures.

No external API, database or Kubernetes resources
are accessed.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.app.services.scheduling_constraints import (
    ExecutionCandidate,
    SchedulingConstraintError,
    SchedulingNode,
    WorkloadConstraints,
)

from backend.app.services.which_scheduler import (
    WHICH_POLICY,
    ProfileEnergyEstimate,
    WhichProfileOption,
    select_which,
)


CPU_PROFILE = "sim-cpu"

GPU_PROFILE = "sim-accelerator"

EQUIVALENCE_KEY = "same-inference-result"


# ==================================================
# 1. TEST FIXTURES
# ==================================================

@pytest.fixture
def as_of():

    return datetime(
        2026, 11, 25, 3, 30,
        tzinfo=timezone.utc,
    )


@pytest.fixture
def workload(as_of):

    return WorkloadConstraints(

        workload_id="which-test-workload",

        criticality="flexible",

        cpu_millicores=250,

        memory_mib=64,

        allow_delay=False,

        allowed_execution_profiles={
            CPU_PROFILE,
            GPU_PROFILE,
        },

        deadline_at=as_of + timedelta(minutes=10),
    )


@pytest.fixture
def node():

    return SchedulingNode(

        node_name="synthetic-node",

        region="IN-SO",

        ready=True,

        available_cpu_millicores=2000,

        available_memory_mib=4096,

        supported_execution_profiles={
            CPU_PROFILE,
            GPU_PROFILE,
        },
    )


@pytest.fixture
def make_option(node, as_of):

    def create(
        profile,
        *,
        runtime=120,
        energy="120",
        scope="whole_device",
        source="synthetic_energy_model",
        method="test_estimate",
        equivalence=EQUIVALENCE_KEY,
    ):

        candidate = ExecutionCandidate(

            candidate_id=f"option-{profile}",

            node=node,

            execution_profile=profile,

            planned_start_at=as_of,

            estimated_runtime_seconds=runtime,
        )

        estimate = None

        if energy is not None:

            estimate = ProfileEnergyEstimate(

                estimated_energy_joules=energy,

                energy_scope=scope,

                source=source,

                method=method,
            )

        return WhichProfileOption(

            candidate=candidate,

            equivalence_key=equivalence,

            energy_estimate=estimate,
        )

    return create


@pytest.fixture
def cpu(make_option):

    return make_option(
        CPU_PROFILE,
        runtime=60,
        energy="120",
    )


@pytest.fixture
def gpu(make_option):

    return make_option(
        GPU_PROFILE,
        runtime=90,
        energy="60",
    )


def resolve(workload, options, as_of):

    return select_which(

        workload,

        options,

        as_of,

        workload_equivalence_key=EQUIVALENCE_KEY,
    )


# ==================================================
# 2. ENERGY-AWARE PROFILE SELECTION
# ==================================================

def test_lowest_energy_profile_selected(
    workload, cpu, gpu, as_of
):

    result = resolve(
        workload,
        [cpu, gpu],
        as_of,
    )

    assert result.available is True

    assert result.policy == WHICH_POLICY

    assert result.eligible_count == 2
    assert result.rejected_count == 0

    assert (
        result.performance_reference.execution_profile
        == CPU_PROFILE
    )

    assert result.recommended_profile == GPU_PROFILE

    assert (
        result.recommended_candidate.estimated_energy_joules
        == Decimal("60")
    )

    assert result.energy_comparison_available is True

    assert result.energy_optimized is True

    assert result.predicted_energy_reduction_percent == (
        Decimal("50")
    )

    assert result.carbon_optimized is False

    assert result.execution_authorized is False


# ==================================================
# 3. EQUAL ENERGY PROTECTION
# ==================================================

def test_equal_energy_prefers_faster_profile(
    workload, cpu, make_option, as_of
):

    gpu = make_option(
        GPU_PROFILE,
        runtime=90,
        energy="120",
    )

    result = resolve(
        workload,
        [gpu, cpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    assert result.energy_comparison_available is True

    assert result.energy_optimized is False


# ==================================================
# 4. DETERMINISTIC PROFILE TIE-BREAKER
# ==================================================

def test_equal_runtime_and_energy_tie_breaker(
    workload, make_option, as_of
):

    result = resolve(

        workload,

        [
            make_option(CPU_PROFILE),
            make_option(GPU_PROFILE),
        ],

        as_of,
    )

    assert result.recommended_profile == GPU_PROFILE


def test_input_order_independent(
    workload, cpu, gpu, as_of
):

    first = resolve(
        workload,
        [cpu, gpu],
        as_of,
    )

    second = resolve(
        workload,
        iter([gpu, cpu]),
        as_of,
    )

    assert first == second


# ==================================================
# 5. MISSING ENERGY DATA
# ==================================================

def test_missing_energy_uses_performance_reference(
    workload, cpu, gpu, as_of
):

    gpu = replace(
        gpu,
        energy_estimate=None,
    )

    result = resolve(
        workload,
        [cpu, gpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    assert result.energy_comparison_available is False

    assert result.energy_optimized is False

    assert result.predicted_energy_reduction_percent is None

    assert result.decision_reason == (
        "energy_estimates_incomplete"
    )


# ==================================================
# 6. ENERGY SCOPE PROTECTION
# ==================================================

@pytest.mark.parametrize(
    "both_cpu_package",
    [False, True],
)
def test_whole_device_energy_required(
    workload, cpu, gpu, as_of, both_cpu_package
):

    gpu = replace(

        gpu,

        energy_estimate=replace(
            gpu.energy_estimate,
            energy_scope="attributed_cpu_package",
        ),
    )

    if both_cpu_package:

        cpu = replace(

            cpu,

            energy_estimate=replace(
                cpu.energy_estimate,
                energy_scope="attributed_cpu_package",
            ),
        )

    result = resolve(
        workload,
        [cpu, gpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    assert result.energy_comparison_available is False

    assert result.energy_optimized is False

    assert result.decision_reason == (
        "whole_device_energy_required"
    )


# ==================================================
# 7. INCOMPATIBLE ESTIMATION METHODS
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("source", "different-energy-source"),
        ("method", "different-estimation-method"),
    ],
)
def test_incompatible_energy_provenance(
    workload, cpu, gpu, as_of, field, value
):

    gpu = replace(

        gpu,

        energy_estimate=replace(
            gpu.energy_estimate,
            **{field: value},
        ),
    )

    result = resolve(
        workload,
        [cpu, gpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    assert result.energy_comparison_available is False

    assert result.decision_reason == (
        "energy_estimates_not_comparable"
    )


# ==================================================
# 8. INVALID ENERGY VALUES
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        "0",
        "-1",
        "NaN",
        "Infinity",
        True,
        1.5,
    ],
)
def test_invalid_energy_estimate(value):

    with pytest.raises(SchedulingConstraintError):

        ProfileEnergyEstimate(

            estimated_energy_joules=value,

            energy_scope="whole_device",

            source="test-source",

            method="test-method",
        )


# ==================================================
# 9. INVALID ENERGY METADATA
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("energy_scope", "unknown"),
        ("source", ""),
        ("method", ""),
    ],
)
def test_invalid_energy_metadata(
    cpu, field, value
):

    with pytest.raises(SchedulingConstraintError):

        replace(
            cpu.energy_estimate,
            **{field: value},
        )


# ==================================================
# 10. DEADLINE PROTECTION
# ==================================================

def test_low_energy_profile_misses_deadline(
    workload, cpu, gpu, as_of
):

    restricted = replace(

        workload,

        deadline_at=as_of + timedelta(seconds=75),
    )

    result = resolve(
        restricted,
        [cpu, gpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    assert result.rejected_count == 1

    rejected = next(
        item
        for item in result.evaluations
        if not item.eligible
    )

    assert rejected.rejection_reasons == (
        "estimated_completion_exceeds_deadline",
    )


# ==================================================
# 11. WORKLOAD AND NODE PROFILE COMPATIBILITY
# ==================================================

def test_disallowed_profile_rejected(
    workload, cpu, gpu, as_of
):

    restricted = replace(

        workload,

        allowed_execution_profiles={CPU_PROFILE},
    )

    result = resolve(
        restricted,
        [cpu, gpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    rejected = next(
        item
        for item in result.evaluations
        if not item.eligible
    )

    assert rejected.rejection_reasons == (
        "execution_profile_not_allowed",
    )


def test_unsupported_profile_rejected(
    workload, cpu, gpu, node, as_of
):

    restricted_node = replace(

        node,

        supported_execution_profiles={CPU_PROFILE},
    )

    options = [

        replace(

            option,

            candidate=replace(
                option.candidate,
                node=restricted_node,
            ),
        )

        for option in [cpu, gpu]
    ]

    result = resolve(
        workload,
        options,
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    rejected = next(
        item
        for item in result.evaluations
        if not item.eligible
    )

    assert rejected.rejection_reasons == (
        "execution_profile_not_supported",
    )


# ==================================================
# 12. WORKLOAD EQUIVALENCE
# ==================================================

@pytest.mark.parametrize(
    "equivalence",
    [
        None,
        "different-inference-result",
    ],
)
def test_unconfirmed_equivalence_rejected(
    workload, cpu, gpu, as_of, equivalence
):

    gpu = replace(
        gpu,
        equivalence_key=equivalence,
    )

    result = resolve(
        workload,
        [cpu, gpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    rejected = next(
        item
        for item in result.evaluations
        if not item.eligible
    )

    assert rejected.rejection_reasons == (
        "workload_equivalence_not_confirmed",
    )


# ==================================================
# 13. ALL PROFILES INELIGIBLE
# ==================================================

def test_all_profiles_rejected(
    workload, cpu, gpu, node, as_of
):

    offline = replace(
        node,
        ready=False,
    )

    options = [

        replace(

            option,

            candidate=replace(
                option.candidate,
                node=offline,
            ),
        )

        for option in [cpu, gpu]
    ]

    result = resolve(
        workload,
        options,
        as_of,
    )

    assert result.available is False

    assert result.recommended_profile is None

    assert result.rejected_count == 2

    assert result.execution_authorized is False


# ==================================================
# 14. EMPTY AND SINGLE OPTION
# ==================================================

def test_empty_options(workload, as_of):

    result = resolve(
        workload,
        [],
        as_of,
    )

    assert result.available is False

    assert result.decision_reason == (
        "no_execution_profiles"
    )


def test_single_eligible_profile(
    workload, cpu, as_of
):

    result = resolve(
        workload,
        [cpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    assert result.energy_comparison_available is False

    assert result.energy_optimized is False

    assert result.decision_reason == (
        "only_one_eligible_execution_profile"
    )


# ==================================================
# 15. DUPLICATE IDENTITY PROTECTION
# ==================================================

@pytest.mark.parametrize(
    "field",
    [
        "candidate_id",
        "execution_profile",
    ],
)
def test_duplicate_option_identity(
    workload, cpu, gpu, as_of, field
):

    duplicate = replace(

        gpu,

        candidate=replace(

            gpu.candidate,

            **{
                field: getattr(
                    cpu.candidate,
                    field,
                )
            },
        ),
    )

    with pytest.raises(SchedulingConstraintError):

        resolve(
            workload,
            [cpu, duplicate],
            as_of,
        )


# ==================================================
# 16. WHERE / WHICH SEPARATION
# ==================================================

def test_different_node_snapshot_rejected(
    workload, cpu, gpu, as_of
):

    different_node = replace(

        gpu.candidate.node,

        node_name="another-node",
    )

    gpu = replace(

        gpu,

        candidate=replace(
            gpu.candidate,
            node=different_node,
        ),
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="same node snapshot",
    ):

        resolve(
            workload,
            [cpu, gpu],
            as_of,
        )


# ==================================================
# 17. WHEN / WHICH SEPARATION
# ==================================================

@pytest.mark.parametrize(
    "offset",
    [-1, 3600],
)
def test_non_immediate_profile_rejected(
    workload, gpu, as_of, offset
):

    invalid = replace(

        gpu,

        candidate=replace(

            gpu.candidate,

            planned_start_at=(
                as_of + timedelta(seconds=offset)
            ),
        ),
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="immediate execution time",
    ):

        resolve(
            workload,
            [invalid],
            as_of,
        )


# ==================================================
# 18. INVALID INPUTS
# ==================================================

@pytest.mark.parametrize(
    "options",
    [None, [None]],
)
def test_invalid_options(
    workload, as_of, options
):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            workload,
            options,
            as_of,
        )


def test_invalid_workload(as_of):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            None,
            [],
            as_of,
        )


# ==================================================
# 19. PERFORMANCE REFERENCE ALREADY EFFICIENT
# ==================================================

def test_reference_already_lowest_energy(
    workload, cpu, make_option, as_of
):

    gpu = make_option(

        GPU_PROFILE,

        runtime=90,

        energy="150",
    )

    result = resolve(
        workload,
        [cpu, gpu],
        as_of,
    )

    assert result.recommended_profile == CPU_PROFILE

    assert result.energy_comparison_available is True

    assert result.energy_optimized is False

    assert result.decision_reason == (
        "reference_already_lowest_estimated_energy"
    )

    assert result.predicted_energy_reduction_percent is None
