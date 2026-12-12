"""Measured CPU/GPU advisory using the existing WHICH engine."""

import json
import math

from pathlib import Path
from datetime import datetime, timedelta, timezone

from backend.app.services.which_scheduler import (
    WhichProfileOption,
    select_which,
)

from backend.app.services.scheduling_constraints import (
    SchedulingNode,
    ExecutionCandidate,
    WorkloadConstraints,
)

CPU = "research-fp32-cpu"
GPU = "research-fp32-cuda"

SIGNATURE = {
    "operation": "fp32_matrix_multiplication",
    "matrix_size": 1536,
    "iterations": 768,
    "cpu_threads": 4,
    "initial_tensor_transfer_included": False,
}

EVIDENCE = (
    Path(__file__).resolve().parents[3]
    / "research/which/final-measured-profiles.json"
)


def advise(
    deadline_seconds=30,
    gpu_available=False,
    cpu_available=True,
    signature=None,
    environment="host",
    criticality="flexible",
    available_cpu=4000,
    available_memory=1024,
    ready=True,
):

    flags = {
        "research_only": True,
        "automatic_execution": False,
        "execution_authorized": False,
        "energy_optimized": False,
        "carbon_optimized": False,
        "whole_system_energy_verified": False,
        "live_capacity_verified": False,
        "end_to_end_sla_verified": False,
        "runtime_scope": "compute_only",
        "environment": environment,
    }

    def blocked(reason):
        return {
            **flags,
            "recommended_profile": None,
            "decision_reason": reason,
            "candidates": [],
        }

    if type(deadline_seconds) is not int:
        raise ValueError("Invalid deadline")

    if not 1 <= deadline_seconds <= 86400:
        raise ValueError("Invalid deadline")

    if type(gpu_available) is not bool:
        raise ValueError("Invalid GPU availability")

    if type(cpu_available) is not bool:
        raise ValueError("Invalid CPU availability")

    if signature is None:
        signature = SIGNATURE

    if signature != SIGNATURE:
        return blocked("no_matching_workload_evidence")

    if environment != "host":
        return blocked("containerized_profiles_not_qualified")

    data = json.loads(EVIDENCE.read_text())

    if data["workload"] != SIGNATURE:
        raise ValueError("Evidence signature mismatch")

    if data["source_sha256"] != (
        "f413ab962ee772d4f2665d527a763da14"
        "a09006455b14ea22b75ac997faa5942"
    ):
        raise ValueError("Evidence provenance mismatch")

    now = datetime.now(timezone.utc)

    supported = set()

    if cpu_available:
        supported.add(CPU)

    if gpu_available:
        supported.add(GPU)

    node = SchedulingNode(
        node_name="local-research-node",
        region="IN-SO",
        ready=ready,
        available_cpu_millicores=available_cpu,
        available_memory_mib=available_memory,
        supported_execution_profiles=supported,
    )

    workload = WorkloadConstraints(
        workload_id="fixed-fp32-matmul",
        criticality=criticality,
        cpu_millicores=4000,
        memory_mib=1024,
        allow_delay=False,
        allowed_execution_profiles={CPU, GPU},
        deadline_at=now + timedelta(seconds=deadline_seconds),
    )

    options = []

    for device, profile in (("cpu", CPU), ("cuda", GPU)):

        measured = data["profiles"][device]

        maximum = measured["maximum_observed_runtime_seconds"]

        if (
            type(maximum) not in (int, float)
            or not math.isfinite(maximum)
            or maximum <= 0
            or measured["samples"] != 4
        ):
            raise ValueError("Invalid runtime evidence")

        candidate = ExecutionCandidate(
            candidate_id=profile,
            node=node,
            execution_profile=profile,
            planned_start_at=now,
            estimated_runtime_seconds=math.ceil(maximum),
        )

        options.append(
            WhichProfileOption(
                candidate=candidate,
                equivalence_key="fixed-fp32-1536-768",
                energy_estimate=None,
            )
        )

    result = select_which(
        workload,
        options,
        now,
        workload_equivalence_key="fixed-fp32-1536-768",
    )

    return {
        **flags,
        "policy": result.policy,
        "recommended_profile": result.recommended_profile,
        "decision_reason": result.decision_reason,
        "energy_comparison_available":
            result.energy_comparison_available,
        "candidates": [
            {
                "profile": item.execution_profile,
                "eligible": item.eligible,
                "estimated_compute_seconds":
                    item.candidate.estimated_runtime_seconds,
                "rejection_reasons":
                    list(item.rejection_reasons),
            }
            for item in result.evaluations
        ],
    }
