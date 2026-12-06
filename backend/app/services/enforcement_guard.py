"""
CarbonFlow-Edge fail-closed enforcement preflight guard.

Milestone 5.14.8.1

Read-only inspection of persisted scheduling decisions.

No database writes, provider requests,
Kubernetes actions or execution authorization.
"""

from dataclasses import dataclass

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
)

from backend.app.services.decision_persistence import (
    StoredDecision,
    get_decision,
)


ENFORCEMENT_POLICY = "fail_closed_preflight_v1"

HISTORICAL_STATUSES = (
    "succeeded",
    "failed",
    "cancelled",
)

PENDING_STATUSES = (
    "submitted",
    "queued",
)

VALID_STATUSES = (
    "submitted",
    "queued",
    "running",
    *HISTORICAL_STATUSES,
)

SYSTEM_BLOCKERS = (
    "enforcement_globally_disabled",
    "trusted_carbon_evidence_not_verified",
    "qualified_energy_model_not_verified",
    "execution_approval_not_implemented",
    "live_resource_revalidation_not_implemented",
    "migration_hysteresis_not_implemented",
    "execution_deduplication_not_implemented",
)


# ==================================================
# 1. PREFLIGHT RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class EnforcementPreflightResult:

    decision_id: str
    workload_id: str
    mode: str
    decision_status: str
    policy: str
    audit_checks_passed: bool
    candidate_id_for_review: str | None
    blockers: tuple[str, ...]

    @property
    def blocker_count(self) -> int:
        return len(self.blockers)

    @property
    def dry_run(self) -> bool:
        return True

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def enforcement_ready(self) -> bool:
        return False

    @property
    def automatic_actions_enabled(self) -> bool:
        return False

    @property
    def status(self) -> str:
        return "blocked"


# ==================================================
# 2. AUDIT CONSISTENCY VALIDATION
# ==================================================

def audit_checks_pass(
    record: StoredDecision,
) -> bool:

    snapshot = record.evaluation_snapshot

    if not isinstance(snapshot, dict):
        return False

    if type(record.schema_version) is not int:
        return False

    if record.schema_version != 1:
        return False

    if record.evidence_origin != "caller_supplied_unverified":
        return False

    if record.execution_authorized is not False:
        return False

    if type(record.carbon_optimized) is not bool:
        return False

    matching_fields = (
        "workload_id",
        "mode",
        "decision_policy",
        "scheduling_policy",
        "decision_status",
        "decision_reason",
        "evidence_origin",
        "schema_version",
    )

    for name in matching_fields:

        if name not in snapshot:
            return False

        if snapshot[name] != getattr(record, name):
            return False

    if type(snapshot["schema_version"]) is not int:
        return False

    for flag in (
        "execution_authorized",
        "automatic_actions_enabled",
        "workload_mutation_authorized",
    ):

        if snapshot.get(flag) is not False:
            return False

    if snapshot.get("shadow_carbon_optimized") is not record.carbon_optimized:
        return False

    workload = snapshot.get("workload")

    if not isinstance(workload, dict):
        return False

    original_status = workload.get("original_status")

    if original_status not in VALID_STATUSES:
        return False

    effective = workload.get("effective_constraints")

    if not isinstance(effective, dict):
        return False

    if effective.get("workload_id") != record.workload_id:
        return False

    expected_historical = (
        original_status in HISTORICAL_STATUSES
    )

    if snapshot.get("historical_analysis_only") is not expected_historical:
        return False

    assumptions = snapshot.get("assumptions")

    if not isinstance(assumptions, dict):
        return False

    for flag in (
        "provider_authentication_verified",
        "actual_emissions_reduction_verified",
    ):

        if assumptions.get(flag) is not False:
            return False

    # Missing fields must not be treated as
    # explicitly supplied null values.

    if "recommendation" not in snapshot:
        return False

    if "shadow_candidate" not in snapshot:
        return False

    recommendation = snapshot["recommendation"]

    shadow = snapshot["shadow_candidate"]

    has_recommendation = recommendation is not None

    if snapshot.get("recommendation_available") is not has_recommendation:
        return False

    if snapshot.get("review_required") is not has_recommendation:
        return False

    if snapshot.get("shadow_result_available") is not (shadow is not None):
        return False

    # Validate operating mode and decision status.

    if record.mode == "observe":

        if record.decision_status not in (
            "observed",
            "unavailable",
        ):
            return False

        if has_recommendation:
            return False

    elif record.mode == "advise":

        if record.decision_status not in (
            "carbon_recommendation",
            "reference_recommendation",
            "unavailable",
        ):
            return False

        if record.decision_status == "unavailable":

            if has_recommendation:
                return False

        elif not has_recommendation:

            return False

    else:

        return False

    # Validate unavailable decisions.

    if record.decision_status == "unavailable":

        if shadow is not None:
            return False

        if record.carbon_optimized is not False:
            return False

    elif shadow is None:

        return False

    # Validate optimization status.

    if record.decision_status == "carbon_recommendation":

        if record.carbon_optimized is not True:
            return False

    if record.decision_status == "reference_recommendation":

        if record.carbon_optimized is not False:
            return False

    # Validate any available shadow candidate.

    if shadow is not None:

        if not isinstance(shadow, dict):
            return False

        candidate_id = shadow.get("candidate_id")

        if (
            not isinstance(candidate_id, str)
            or not candidate_id.strip()
        ):
            return False

        if shadow.get("eligible") is not True:
            return False

        if shadow.get("execution_authorized") is not False:
            return False

    # Validate the exposed recommendation.

    if has_recommendation:

        if not isinstance(recommendation, dict):
            return False

        if recommendation != shadow:
            return False

        candidate_id = recommendation.get("candidate_id")

        if (
            not isinstance(candidate_id, str)
            or not candidate_id.strip()
        ):
            return False

        if recommendation.get("eligible") is not True:
            return False

        if recommendation.get("execution_authorized") is not False:
            return False

    return True


# ==================================================
# 3. FAIL-CLOSED ENFORCEMENT ASSESSMENT
# ==================================================

def assess_enforcement(
    record: StoredDecision,
) -> EnforcementPreflightResult:

    """
    Assess a stored decision without authorizing execution.

    All system-level blockers remain unconditional.
    """

    if not isinstance(record, StoredDecision):

        raise SchedulingConstraintError(
            "Expected a stored scheduling decision."
        )

    blockers = list(SYSTEM_BLOCKERS)

    checks_passed = audit_checks_pass(record)

    candidate_id = None

    if not checks_passed:

        blockers.append(
            "audit_snapshot_inconsistent"
        )

    else:

        snapshot = record.evaluation_snapshot

        original_status = snapshot[
            "workload"
        ]["original_status"]

        if original_status in HISTORICAL_STATUSES:

            blockers.append(
                "historical_workload"
            )

        elif original_status not in PENDING_STATUSES:

            blockers.append(
                "workload_not_pending"
            )

        if record.mode == "observe":

            blockers.append(
                "observe_mode_cannot_execute"
            )

        if record.decision_status != "carbon_recommendation":

            blockers.append(
                "no_carbon_optimized_recommendation"
            )

        recommendation = snapshot["recommendation"]

        if recommendation is not None:

            candidate_id = recommendation["candidate_id"]

    return EnforcementPreflightResult(

        decision_id=record.id,

        workload_id=record.workload_id,

        mode=record.mode,

        decision_status=record.decision_status,

        policy=ENFORCEMENT_POLICY,

        audit_checks_passed=checks_passed,

        candidate_id_for_review=candidate_id,

        blockers=tuple(blockers),
    )


# ==================================================
# 4. READ-ONLY PERSISTENT DECISION LOOKUP
# ==================================================

def read_enforcement_preflight(
    decision_id: str,
) -> EnforcementPreflightResult:

    """
    Retrieve and assess an existing persisted decision.

    Missing decision errors propagate to the caller.
    No database mutations are performed.
    """

    record = get_decision(decision_id)

    return assess_enforcement(record)
