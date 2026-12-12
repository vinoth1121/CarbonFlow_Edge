from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest

from backend.app.services.which_measured import (
    CPU,
    CUDA,
    SIGNATURE,
    advise_measured,
)

from backend.app.services.scheduling_constraints import (
    SchedulingNode,
    WorkloadConstraints,
)


NOW = datetime.now(timezone.utc)


def evaluate(
    profiles=(CPU, CUDA),
    allowed=(CPU, CUDA),
    deadline=30,
    ready=True,
    cpu=8000,
    environment="host",
    signature=None,
):

    node = SchedulingNode(
        node_name="research-node",
        region="IN-SO",
        ready=ready,
        available_cpu_millicores=cpu,
        available_memory_mib=8192,
        supported_execution_profiles=profiles,
    )

    workload = WorkloadConstraints(
        workload_id="fixed-matmul",
        criticality="flexible",
        cpu_millicores=4000,
        memory_mib=1024,
        allow_delay=False,
        allowed_execution_profiles=allowed,
        deadline_at=NOW + timedelta(
            seconds=deadline
        ),
    )

    return advise_measured(
        workload,
        node,
        NOW,
        signature=(
            SIGNATURE
            if signature is None
            else signature
        ),
        environment=environment,
    )


def test_gpu_performance_preferred():

    result = evaluate()

    assert result["recommended_profile"] == CUDA

    assert result["decision_reason"] == (
        "energy_estimates_incomplete"
    )

    assert result["energy_comparison_available"] is False


def test_cpu_fallback():

    result = evaluate(profiles=(CPU,))

    assert result["recommended_profile"] == CPU


def test_gpu_not_permitted():

    result = evaluate(allowed=(CPU,))

    assert result["recommended_profile"] == CPU


def test_no_supported_profiles():

    assert evaluate(
        profiles=()
    )["recommended_profile"] is None


def test_compute_deadline():

    result = evaluate(deadline=3)

    assert result["recommended_profile"] == CUDA

    assert result["end_to_end_sla_verified"] is False


def test_impossible_deadline():

    assert evaluate(
        deadline=1
    )["recommended_profile"] is None


def test_cpu_fallback_deadline_rejected():

    assert evaluate(
        profiles=(CPU,), deadline=10
    )["recommended_profile"] is None


def test_node_unready():

    assert evaluate(
        ready=False
    )["recommended_profile"] is None


def test_cpu_capacity_insufficient():

    assert evaluate(
        cpu=2000
    )["recommended_profile"] is None


def test_unknown_workload():

    result = evaluate(
        signature={
            **SIGNATURE,
            "matrix_size": 256,
        }
    )

    assert result["recommended_profile"] is None

    assert result["decision_reason"] == (
        "no_matching_workload_evidence"
    )


def test_kubernetes_execution_blocked():

    result = evaluate(
        environment="kubernetes"
    )

    assert result["recommended_profile"] is None

    assert result["decision_reason"] == (
        "containerized_profiles_not_qualified"
    )


def test_no_unsupported_claims():

    result = evaluate()

    for flag in (
        "execution_authorized",
        "automatic_execution",
        "energy_optimized",
        "carbon_optimized",
        "live_capacity_verified",
    ):

        assert result[flag] is False


def test_rounded_runtime_estimates():

    result = evaluate()

    estimates = {
        row["profile"]:
            row["estimated_compute_seconds"]

        for row in result["candidates"]
    }

    assert estimates == {
        CPU: 14,
        CUDA: 2,
    }
