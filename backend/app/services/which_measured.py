"""Measured CPU/GPU compute-only scheduling advisory.

Delegates candidate selection to the existing WHICH scheduler.
No workload submission, hardware activation or carbon claim.
"""

import json
import math

from pathlib import Path

from backend.app.services.scheduling_constraints import (
    ExecutionCandidate,
    SchedulingNode,
    WorkloadConstraints,
    SchedulingConstraintError,
)

from backend.app.services.which_scheduler import (
    WhichProfileOption,
    select_which,
)


CPU = "research-fp32-cpu"
CUDA = "research-fp32-cuda"

EQUIVALENCE = "fp32-matmul-1536x1536-768-v1"

SIGNATURE = {
    "operation": "fp32_matrix_multiplication",
    "matrix_size": 1536,
    "iterations": 768,
    "cpu_threads": 4,
    "initial_tensor_transfer_included": False,
}

EVIDENCE = (
    Path(__file__).resolve().parents[3]
    / "research/which/fp32-1536-evidence.json"
)


def load_evidence():

    data = json.loads(EVIDENCE.read_text())

    if data.get("workload") != SIGNATURE:

        raise ValueError(
            "Measured workload signature mismatch"
        )

    if data.get("source_sha256") != (
        "f413ab962ee772d4f2665d527a763da14"
        "a09006455b14ea22b75ac997faa5942"
    ):

        raise ValueError(
            "Unexpected benchmark provenance"
        )

    for device in ("cpu", "cuda"):

        profile = data["profiles"][device]

        maximum = profile[
            "maximum_observed_runtime_seconds"
        ]

        if (
            profile["samples"] != 4
            or type(maximum) not in (int, float)
            or not math.isfinite(maximum)
            or maximum <= 0
        ):

            raise ValueError(
                "Invalid performance evidence"
            )

    return data


def advise_measured(
    workload,
    node,
    as_of,
    *,
    signature,
    environment="host",
):

    if not isinstance(workload, WorkloadConstraints):

        raise SchedulingConstraintError(
            "Invalid workload constraints"
        )

    if not isinstance(node, SchedulingNode):

        raise SchedulingConstraintError(
            "Invalid scheduling node"
        )

    if environment not in ("host", "kubernetes"):

        raise ValueError(
            "Unsupported execution environment"
        )

    flags = {
        "research_only": True,
        "execution_authorized": False,
        "automatic_execution": False,
        "energy_optimized": False,
        "carbon_optimized": False,
        "end_to_end_sla_verified": False,
        "live_capacity_verified": False,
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

    if json.dumps(
        signature, sort_keys=True
    ) != json.dumps(
        SIGNATURE, sort_keys=True
    ):

        return blocked(
            "no_matching_workload_evidence"
        )

    # Host benchmarks do not establish container
    # compatibility or Kubernetes execution readiness.

    if environment == "kubernetes":

        return blocked(
            "containerized_profiles_not_qualified"
        )

    # The measured CPU configuration used four threads.
    # Require at least this much declared CPU capacity.

    if workload.cpu_millicores < 4000:

        return blocked(
            "measured_cpu_configuration_mismatch"
        )

    data = load_evidence()

    options = []

    for device, profile in (
        ("cpu", CPU),
        ("cuda", CUDA),
    ):

        observed = data["profiles"][device]

        runtime = math.ceil(
            observed["maximum_observed_runtime_seconds"]
        )

        candidate = ExecutionCandidate(
            candidate_id=profile,
            node=node,
            execution_profile=profile,
            planned_start_at=as_of,
            estimated_runtime_seconds=runtime,
        )

        options.append(
            WhichProfileOption(
                candidate=candidate,
                equivalence_key=EQUIVALENCE,

                # CPU package energy is not comparable
                # whole-device CPU/GPU energy evidence.

                energy_estimate=None,
            )
        )

    result = select_which(
        workload,
        options,
        as_of,
        workload_equivalence_key=EQUIVALENCE,
    )

    return {
        **flags,
        "policy": result.policy,
        "recommended_profile":
            result.recommended_profile,

        "decision_reason":
            result.decision_reason,

        "energy_comparison_available":
            result.energy_comparison_available,

        "candidates": [
            {
                "profile": item.execution_profile,
                "eligible": item.eligible,

                "estimated_compute_seconds":
                    item.candidate
                    .estimated_runtime_seconds,

                "rejection_reasons":
                    list(item.rejection_reasons),
            }
            for item in result.evaluations
        ],
    }
