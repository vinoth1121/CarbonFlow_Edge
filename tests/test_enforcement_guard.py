
"""
CarbonFlow-Edge enforcement guard tests.

Uses synthetic stored decision objects.
No production database or Kubernetes access.
"""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime

import pytest

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
)

from backend.app.services.decision_persistence import (
    StoredDecision,
    DecisionNotFound,
)

from backend.app.services import enforcement_guard as guard

from backend.app.services.enforcement_guard import (
    ENFORCEMENT_POLICY,
    SYSTEM_BLOCKERS,
    assess_enforcement,
    read_enforcement_preflight,
)


DECISION_ID = "12345678-1234-4234-8234-123456789abc"

WORKLOAD_ID = "22345678-1234-4234-8234-123456789abc"


# ==================================================
# 1. SYNTHETIC AUDIT FIXTURE
# ==================================================

@pytest.fixture
def make_record():

    def create(
        mode="advise",
        status="carbon_recommendation",
        workload_status="submitted",
    ):

        optimized = (
            status == "carbon_recommendation"
        )

        candidate = {
            "candidate_id": "synthetic-candidate",
            "eligible": True,
            "execution_authorized": False,
        }

        shadow = (
            None
            if status == "unavailable"
            else deepcopy(candidate)
        )

        recommendation = (
            deepcopy(candidate)
            if (
                mode == "advise"
                and status != "unavailable"
            )
            else None
        )

        snapshot = {

            "schema_version": 1,

            "workload_id": WORKLOAD_ID,

            "mode": mode,

            "decision_policy": (
                "observe_advise_guard_v1"
            ),

            "scheduling_policy": (
                "joint_carbon_minimization_v1"
            ),

            "decision_status": status,

            "decision_reason": "synthetic_test",

            "evidence_origin": (
                "caller_supplied_unverified"
            ),

            "historical_analysis_only": (
                workload_status in (
                    "succeeded",
                    "failed",
                    "cancelled",
                )
            ),

            "workload": {

                "original_status": workload_status,

                "effective_constraints": {
                    "workload_id": WORKLOAD_ID,
                },
            },

            "assumptions": {

                "provider_authentication_verified": False,

                "actual_emissions_reduction_verified": False,
            },

            "shadow_candidate": shadow,

            "shadow_result_available": (
                shadow is not None
            ),

            "shadow_carbon_optimized": optimized,

            "recommendation": recommendation,

            "recommendation_available": (
                recommendation is not None
            ),

            "review_required": (
                recommendation is not None
            ),

            "execution_authorized": False,

            "automatic_actions_enabled": False,

            "workload_mutation_authorized": False,
        }

        return StoredDecision(

            id=DECISION_ID,

            workload_id=WORKLOAD_ID,

            mode=mode,

            decision_policy=(
                "observe_advise_guard_v1"
            ),

            scheduling_policy=(
                "joint_carbon_minimization_v1"
            ),

            decision_status=status,

            decision_reason="synthetic_test",

            evidence_origin=(
                "caller_supplied_unverified"
            ),

            eligible_count=(
                0 if status == "unavailable" else 1
            ),

            rejected_count=0,

            scored_count=(
                1 if optimized else 0
            ),

            carbon_optimized=optimized,

            execution_authorized=False,

            schema_version=1,

            evaluation_snapshot=snapshot,

            evaluated_at=datetime(
                2026, 11, 26, 0, 0,
            ),

            created_at=datetime(
                2026, 11, 26, 0, 1,
            ),
        )

    return create


# ==================================================
# 2. VALID RECOMMENDATION REMAINS BLOCKED
# ==================================================

def test_valid_carbon_decision_blocked(make_record):

    record = make_record()

    result = assess_enforcement(record)

    assert result.policy == ENFORCEMENT_POLICY

    assert result.audit_checks_passed is True

    assert result.candidate_id_for_review == (
        "synthetic-candidate"
    )

    assert result.blockers == SYSTEM_BLOCKERS

    assert result.blocker_count == 7

    assert result.status == "blocked"

    assert result.dry_run is True

    assert result.execution_authorized is False

    assert result.enforcement_ready is False

    assert result.automatic_actions_enabled is False


# ==================================================
# 3. NON-OPTIMIZED DECISION MODES
# ==================================================

@pytest.mark.parametrize(
    "mode,status",
    [
        ("observe", "observed"),
        ("advise", "reference_recommendation"),
        ("advise", "unavailable"),
    ],
)
def test_other_decisions_blocked(
    make_record,
    mode,
    status,
):

    record = make_record(
        mode=mode,
        status=status,
    )

    result = assess_enforcement(record)

    assert result.audit_checks_passed is True

    assert "no_carbon_optimized_recommendation" in (
        result.blockers
    )

    if mode == "observe":

        assert "observe_mode_cannot_execute" in (
            result.blockers
        )

        assert result.candidate_id_for_review is None

    assert result.execution_authorized is False


# ==================================================
# 4. HISTORICAL WORKLOAD PROTECTION
# ==================================================

@pytest.mark.parametrize(
    "status",
    ["succeeded", "failed", "cancelled"],
)
def test_historical_workload_blocked(
    make_record,
    status,
):

    record = make_record(
        workload_status=status,
    )

    result = assess_enforcement(record)

    assert result.audit_checks_passed is True

    assert "historical_workload" in result.blockers

    assert result.execution_authorized is False


def test_running_workload_blocked(make_record):

    result = assess_enforcement(

        make_record(
            workload_status="running",
        )
    )

    assert result.audit_checks_passed is True

    assert "workload_not_pending" in result.blockers

    assert result.execution_authorized is False


# ==================================================
# 5. INCONSISTENT AUDIT PROTECTION
# ==================================================

@pytest.mark.parametrize(
    "case",
    [
        "wrong_workload_id",
        "authorization_override",
        "automatic_actions",
        "provider_verification_override",
        "missing_recommendation",
        "candidate_mismatch",
        "incorrect_historical_label",
        "invalid_snapshot_type",
    ],
)
def test_inconsistent_snapshot(
    make_record,
    case,
):

    record = make_record()

    snapshot = record.evaluation_snapshot

    if case == "wrong_workload_id":

        snapshot["workload_id"] = "incorrect"

    elif case == "authorization_override":

        snapshot["execution_authorized"] = True

    elif case == "automatic_actions":

        snapshot["automatic_actions_enabled"] = True

    elif case == "provider_verification_override":

        snapshot["assumptions"][
            "provider_authentication_verified"
        ] = True

    elif case == "missing_recommendation":

        snapshot.pop("recommendation")

    elif case == "candidate_mismatch":

        snapshot["recommendation"][
            "candidate_id"
        ] = "different-candidate"

    elif case == "incorrect_historical_label":

        snapshot["historical_analysis_only"] = True

    elif case == "invalid_snapshot_type":

        record = replace(
            record,
            evaluation_snapshot=None,
        )

    result = assess_enforcement(record)

    assert result.audit_checks_passed is False

    assert "audit_snapshot_inconsistent" in (
        result.blockers
    )

    assert result.candidate_id_for_review is None

    assert result.enforcement_ready is False

    assert result.execution_authorized is False


# ==================================================
# 6. READ-ONLY LOOKUP
# ==================================================

def test_read_only_lookup(make_record, monkeypatch):

    record = make_record()

    original = deepcopy(record.evaluation_snapshot)

    def fake_lookup(identifier):

        assert identifier == DECISION_ID

        return record

    monkeypatch.setattr(
        guard,
        "get_decision",
        fake_lookup,
    )

    result = read_enforcement_preflight(
        DECISION_ID
    )

    assert result.decision_id == DECISION_ID

    assert result.audit_checks_passed is True

    assert record.evaluation_snapshot == original

    assert result.execution_authorized is False


def test_missing_decision_propagated(monkeypatch):

    def missing(identifier):

        raise DecisionNotFound(
            "Scheduling decision not found."
        )

    monkeypatch.setattr(
        guard,
        "get_decision",
        missing,
    )

    with pytest.raises(DecisionNotFound):

        read_enforcement_preflight(DECISION_ID)


# ==================================================
# 7. INVALID RECORD TYPE
# ==================================================

def test_invalid_record_type():

    with pytest.raises(SchedulingConstraintError):

        assess_enforcement(None)

