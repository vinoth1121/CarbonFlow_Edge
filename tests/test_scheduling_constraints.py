
"""
CarbonFlow-Edge scheduling constraint tests.

Uses synthetic workload and node configurations.

No real Kubernetes resources, production database
records or external carbon services are accessed.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
    WorkloadConstraints,
    SchedulingNode,
    ExecutionCandidate,
    evaluate_candidate,
)


# ==================================================
# 1. TEST FIXTURES
# ==================================================

@pytest.fixture
def as_of():

    return datetime(
        2026, 11, 25,
        3, 0,
        tzinfo=timezone.utc,
    )


@pytest.fixture
def workload(as_of):

    return WorkloadConstraints(
        workload_id="test-workload",
        criticality="flexible",
        cpu_millicores=250,
        memory_mib=64,
        allow_delay=True,
        allowed_execution_profiles=frozenset({
            "energy-benchmark",
        }),
        deadline_at=as_of + timedelta(hours=2),
    )


@pytest.fixture
def node():

    return SchedulingNode(
        node_name="test-node",
        region="IN-SO",
        ready=True,
        available_cpu_millicores=1000,
        available_memory_mib=1024,
        supported_execution_profiles=frozenset({
            "energy-benchmark",
        }),
    )


@pytest.fixture
def candidate(node, as_of):

    return ExecutionCandidate(
        candidate_id="candidate-1",
        node=node,
        execution_profile="energy-benchmark",
        planned_start_at=as_of,
        estimated_runtime_seconds=120,
    )


# ==================================================
# 2. VALID IMMEDIATE EXECUTION
# ==================================================

def test_immediate_execution(
    workload, candidate, as_of
):

    exact_resources = replace(
        candidate.node,
        available_cpu_millicores=250,
        available_memory_mib=64,
    )

    candidate = replace(
        candidate,
        node=exact_resources,
    )

    result = evaluate_candidate(
        workload, candidate, as_of
    )

    assert result.eligible is True
    assert result.rejection_reasons == ()
    assert result.start_delay_seconds == 0
    assert result.workload_id == workload.workload_id
    assert result.candidate_id == candidate.candidate_id
    assert result.node_name == candidate.node.node_name

    assert result.estimated_finish_at == (
        as_of + timedelta(seconds=120)
    )

    assert result.execution_authorized is False


# ==================================================
# 3. FLEXIBLE WORKLOAD DELAY
# ==================================================

def test_flexible_delayed_execution(
    workload, candidate, as_of
):

    delayed = replace(
        candidate,
        planned_start_at=as_of + timedelta(hours=1),
    )

    result = evaluate_candidate(
        workload, delayed, as_of
    )

    assert result.eligible is True
    assert result.start_delay_seconds == 3600
    assert result.execution_authorized is False


# ==================================================
# 4. EXACT DEADLINE BOUNDARY
# ==================================================

def test_completion_at_deadline(
    workload, candidate, as_of
):

    delayed = replace(
        candidate,
        planned_start_at=(
            workload.deadline_at
            - timedelta(seconds=120)
        ),
    )

    result = evaluate_candidate(
        workload, delayed, as_of
    )

    assert result.eligible is True

    assert result.estimated_finish_at == (
        workload.deadline_at
    )


# ==================================================
# 5. CRITICAL WORKLOAD PROTECTION
# ==================================================

def test_critical_workload_delay_rejected(
    workload, candidate, as_of
):

    critical = replace(
        workload,
        criticality="critical",
    )

    delayed = replace(
        candidate,
        planned_start_at=as_of + timedelta(minutes=10),
    )

    result = evaluate_candidate(
        critical, delayed, as_of
    )

    assert result.eligible is False

    assert result.rejection_reasons == (
        "critical_workload_cannot_be_delayed",
    )

    immediate = evaluate_candidate(
        critical, candidate, as_of
    )

    assert immediate.eligible is True


# ==================================================
# 6. EXPLICIT DELAY PERMISSION
# ==================================================

def test_delay_permission_required(
    workload, candidate, as_of
):

    restricted = replace(
        workload,
        allow_delay=False,
    )

    delayed = replace(
        candidate,
        planned_start_at=as_of + timedelta(minutes=10),
    )

    result = evaluate_candidate(
        restricted, delayed, as_of
    )

    assert result.eligible is False

    assert result.rejection_reasons == (
        "workload_delay_not_permitted",
    )


# ==================================================
# 7. DEADLINE REQUIRED FOR DELAY
# ==================================================

def test_delayed_execution_requires_deadline(
    workload, candidate, as_of
):

    unrestricted = replace(
        workload,
        deadline_at=None,
    )

    delayed = replace(
        candidate,
        planned_start_at=as_of + timedelta(minutes=10),
    )

    result = evaluate_candidate(
        unrestricted, delayed, as_of
    )

    assert result.eligible is False

    assert result.rejection_reasons == (
        "delayed_execution_requires_deadline",
    )

    immediate = evaluate_candidate(
        unrestricted, candidate, as_of
    )

    assert immediate.eligible is True


# ==================================================
# 8. DEADLINE VIOLATION
# ==================================================

def test_deadline_violation(
    workload, candidate, as_of
):

    delayed = replace(
        candidate,
        planned_start_at=(
            workload.deadline_at
            - timedelta(seconds=119)
        ),
    )

    result = evaluate_candidate(
        workload, delayed, as_of
    )

    assert result.eligible is False

    assert result.rejection_reasons == (
        "estimated_completion_exceeds_deadline",
    )


# ==================================================
# 9. PAST EXECUTION TIME
# ==================================================

def test_past_execution_rejected(
    workload, candidate, as_of
):

    past = replace(
        candidate,
        planned_start_at=as_of - timedelta(seconds=1),
    )

    result = evaluate_candidate(
        workload, past, as_of
    )

    assert result.eligible is False

    assert result.rejection_reasons == (
        "execution_start_in_past",
    )


# ==================================================
# 10. NODE RESOURCE CONSTRAINTS
# ==================================================

@pytest.mark.parametrize(
    "field,value,reason",
    [
        (
            "ready",
            False,
            "node_not_ready",
        ),
        (
            "available_cpu_millicores",
            249,
            "insufficient_cpu",
        ),
        (
            "available_memory_mib",
            63,
            "insufficient_memory",
        ),
    ],
)
def test_node_constraints(
    workload,
    candidate,
    as_of,
    field,
    value,
    reason,
):

    restricted_node = replace(
        candidate.node,
        **{field: value},
    )

    restricted_candidate = replace(
        candidate,
        node=restricted_node,
    )

    result = evaluate_candidate(
        workload,
        restricted_candidate,
        as_of,
    )

    assert result.eligible is False
    assert result.rejection_reasons == (reason,)


# ==================================================
# 11. WORKLOAD PROFILE RESTRICTION
# ==================================================

def test_disallowed_execution_profile(
    workload, candidate, as_of
):

    capable_node = replace(
        candidate.node,
        supported_execution_profiles={
            "energy-benchmark",
            "gpu-inference",
        },
    )

    gpu_candidate = replace(
        candidate,
        node=capable_node,
        execution_profile="gpu-inference",
    )

    result = evaluate_candidate(
        workload, gpu_candidate, as_of
    )

    assert result.eligible is False

    assert result.rejection_reasons == (
        "execution_profile_not_allowed",
    )


# ==================================================
# 12. HARDWARE PROFILE COMPATIBILITY
# ==================================================

def test_unsupported_execution_profile(
    workload, candidate, as_of
):

    gpu_workload = replace(
        workload,
        allowed_execution_profiles={
            "gpu-inference",
        },
    )

    gpu_candidate = replace(
        candidate,
        execution_profile="gpu-inference",
    )

    result = evaluate_candidate(
        gpu_workload, gpu_candidate, as_of
    )

    assert result.eligible is False

    assert result.rejection_reasons == (
        "execution_profile_not_supported",
    )


# ==================================================
# 13. MULTIPLE REJECTION REASONS
# ==================================================

def test_multiple_constraint_violations(
    workload, candidate, as_of
):

    restricted_node = replace(
        candidate.node,
        ready=False,
        available_cpu_millicores=0,
        available_memory_mib=0,
    )

    restricted_candidate = replace(
        candidate,
        node=restricted_node,
        execution_profile="gpu-inference",
    )

    result = evaluate_candidate(
        workload,
        restricted_candidate,
        as_of,
    )

    assert result.eligible is False

    assert set(result.rejection_reasons) == {
        "node_not_ready",
        "insufficient_cpu",
        "insufficient_memory",
        "execution_profile_not_allowed",
        "execution_profile_not_supported",
    }

    assert result.execution_authorized is False


# ==================================================
# 14. INVALID WORKLOAD INPUTS
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("criticality", "unknown"),
        ("cpu_millicores", 0),
        ("memory_mib", -1),
        ("allow_delay", "true"),
        ("allowed_execution_profiles", []),
        ("deadline_at", datetime(2026, 11, 25)),
        ("workload_id", ""),
    ],
)
def test_invalid_workload_inputs(
    workload, field, value
):

    with pytest.raises(SchedulingConstraintError):

        replace(
            workload,
            **{field: value},
        )


# ==================================================
# 15. INVALID NODE INPUTS
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("ready", "true"),
        ("available_cpu_millicores", -1),
        ("available_memory_mib", True),
        ("supported_execution_profiles", "cpu"),
    ],
)
def test_invalid_node_inputs(
    node, field, value
):

    with pytest.raises(SchedulingConstraintError):

        replace(
            node,
            **{field: value},
        )


# ==================================================
# 16. INVALID CANDIDATE INPUTS
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("estimated_runtime_seconds", 0),
        ("estimated_runtime_seconds", True),
        ("planned_start_at", datetime(2026, 11, 25)),
        ("node", None),
    ],
)
def test_invalid_candidate_inputs(
    candidate, field, value
):

    with pytest.raises(SchedulingConstraintError):

        replace(
            candidate,
            **{field: value},
        )


# ==================================================
# 17. INVALID EVALUATION OBJECTS
# ==================================================

@pytest.mark.parametrize(
    "invalid_object",
    ["workload", "candidate"],
)
def test_invalid_evaluation_objects(
    workload,
    candidate,
    as_of,
    invalid_object,
):

    if invalid_object == "workload":
        workload = None

    else:
        candidate = None

    with pytest.raises(SchedulingConstraintError):

        evaluate_candidate(
            workload, candidate, as_of
        )


# ==================================================
# 18. TIMEZONE NORMALIZATION
# ==================================================

def test_timezone_normalization(
    workload, candidate, as_of
):

    ist = timezone(
        timedelta(hours=5, minutes=30)
    )

    local_candidate = replace(
        candidate,
        planned_start_at=as_of.astimezone(ist),
    )

    result = evaluate_candidate(
        workload,
        local_candidate,
        as_of,
    )

    assert result.eligible is True
    assert result.planned_start_at == as_of
    assert result.start_delay_seconds == 0
    assert result.planned_start_at.tzinfo == timezone.utc
