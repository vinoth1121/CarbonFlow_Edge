"""Research-only scheduling scenario evaluation."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from backend.app.services.scheduling_constraints import (
    SchedulingNode,
    WorkloadConstraints,
    ExecutionCandidate,
)

from backend.app.services.which_scheduler import (
    ProfileEnergyEstimate,
    WhichProfileOption,
)

from backend.app.services.unified_scheduler import (
    select_unified,
)

from tools.campaign_advisory import estimate_carbon


PROFILES = {
    250: "energy-benchmark-cpu250",
    500: "energy-benchmark",
    1000: "energy-benchmark-cpu1000",
}


def evaluate_scenario(
    advice,
    cpu_limit,
    current_intensity,
    future_intensity,
    delay_seconds,
    deadline_seconds,
    allow_delay=True,
    criticality="flexible",
    node_ready=True,
    available_cpu_millicores=1000,
    available_memory_mib=128,
    as_of=None,
):

    if cpu_limit not in PROFILES:
        raise ValueError("Unsupported CPU profile")

    if not (
        advice["research_evaluation_verified"] is True
        and advice["energy_scope"] == "attributed_cpu_package"
        and advice["cpu_limit_millicores"] == cpu_limit
        and advice["duration_seconds"] == 120
        and advice["execution_authorized"] is False
    ):
        raise ValueError("Invalid research energy evidence")

    if delay_seconds <= 0 or deadline_seconds <= 0:
        raise ValueError("Invalid scheduling time")

    energy = advice["predicted_energy_joules"]

    carbon_now = estimate_carbon(
        energy, current_intensity
    )

    carbon_later = estimate_carbon(
        energy, future_intensity
    )

    now = as_of or datetime.now(timezone.utc)

    profile = PROFILES[cpu_limit]

    # This describes a scenario, not a live node snapshot.
    node = SchedulingNode(
        node_name="asus-tuf-gaming-f16",
        region="IN-SO",
        ready=node_ready,
        available_cpu_millicores=available_cpu_millicores,
        available_memory_mib=available_memory_mib,
        supported_execution_profiles={profile},
    )

    workload = WorkloadConstraints(
        workload_id="research-scenario",
        criticality=criticality,
        cpu_millicores=cpu_limit,
        memory_mib=128,
        allow_delay=allow_delay,
        allowed_execution_profiles={profile},
        deadline_at=now + timedelta(
            seconds=deadline_seconds
        ),
    )

    estimate = ProfileEnergyEstimate(
        estimated_energy_joules=Decimal(str(energy)),
        energy_scope="attributed_cpu_package",
        source="carbonflow-profile-campaign-v1",
        method="profile_median",
    )

    equivalence = f"same-benchmark-profile-{cpu_limit}"

    def option(identifier, start):

        candidate = ExecutionCandidate(
            candidate_id=identifier,
            node=node,
            execution_profile=profile,
            planned_start_at=start,
            estimated_runtime_seconds=120,
        )

        return WhichProfileOption(
            candidate=candidate,
            equivalence_key=equivalence,
            energy_estimate=estimate,
        )

    options = [
        option("immediate", now),
        option(
            "delayed",
            now + timedelta(seconds=delay_seconds),
        ),
    ]

    # Caller-supplied scenarios are not real forecasts.
    # The existing scheduler must not treat them as such.
    result = select_unified(
        workload,
        options,
        forecasts=[],
        as_of=now,
        workload_equivalence_key=equivalence,
    )

    records = []

    for item in result.evaluations:

        candidate = item.candidate

        immediate = candidate.candidate_id == "immediate"

        records.append({
            "candidate_id": candidate.candidate_id,
            "node_name": candidate.node.node_name,
            "execution_profile": candidate.execution_profile,
            "planned_start_at":
                candidate.planned_start_at.isoformat(),
            "estimated_finish_at":
                candidate.estimated_finish_at.isoformat(),
            "eligible": item.eligible,
            "rejection_reasons": list(
                item.rejection_reasons
            ),
            "unified_score_status": item.score_status,
            "predicted_energy_joules": energy,
            "scenario_carbon_intensity":
                current_intensity if immediate
                else future_intensity,
            "scenario_carbon_grams": (
                carbon_now if immediate else carbon_later
            ) if item.eligible else None,
        })

    by_id = {
        row["candidate_id"]: row
        for row in records
    }

    immediate = by_id["immediate"]
    delayed = by_id["delayed"]

    preference = None
    reduction = None

    if immediate["eligible"]:

        preference = "immediate"

        if (
            delayed["eligible"]
            and carbon_now > 0
            and carbon_later < carbon_now
        ):

            improvement = (
                100 * (carbon_now - carbon_later)
                / carbon_now
            )

            # Research scenario threshold only.
            if improvement >= 5:

                preference = "delayed"
                reduction = improvement

    recommended = result.recommended_candidate

    return {
        "status": "research_scenario_only",
        "where": {
            "scenario_node": node.node_name,
            "live_node_verified": False,
            "other_hardware_supported": False,
        },
        "when": {
            "hypothetical_preference": preference,
            "hypothetical_reduction_percent": reduction,
            "carbon_intensity_source": "caller_scenario",
            "forecast_verified": False,
        },
        "which": {
            "cpu_limit_millicores": cpu_limit,
            "execution_profile": profile,
            "profile_selected_by_caller": True,
            "cross_profile_optimization": False,
        },
        "unified_scheduler": {
            "policy": result.policy,
            "recommendation": (
                recommended.candidate.candidate_id
                if recommended else None
            ),
            "decision_reason": result.decision_reason,
            "carbon_optimized": result.carbon_optimized,
            "carbon_comparison_available":
                result.carbon_comparison_available,
        },
        "candidates": records,
        "energy_scope": "attributed_cpu_package",
        "model_provenance": advice["model_provenance"],
        "minimum_scenario_improvement_percent": 5,
        "equal_useful_work_verified": False,
        "production_qualified": False,
        "execution_authorized": False,
        "database_modified": False,
        "workload_submitted": False,
    }
