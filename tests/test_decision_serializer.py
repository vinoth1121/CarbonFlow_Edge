
"""
CarbonFlow-Edge decision audit serialization tests.

Synthetic workload, energy and forecast inputs.

No production MySQL writes or Kubernetes access.
"""

import json

from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.app.models.workload import Workload

from backend.app.models.scheduling_decision import (
    SchedulingDecision,
    AUDIT_SCHEMA_VERSION,
    AUDIT_EVIDENCE_ORIGIN,
)

from backend.app.services.scheduling_constraints import (
    SchedulingNode,
    ExecutionCandidate,
    SchedulingConstraintError,
)

from backend.app.services.workload_constraint_adapter import (
    adapt_workload_constraints,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.which_scheduler import (
    ProfileEnergyEstimate,
    WhichProfileOption,
)

from backend.app.services.decision_engine import (
    EnforcementDisabledError,
)

from backend.app.services.decision_serializer import (
    SERIALIZER_POLICY,
    DecisionAuditPayload,
    DecisionSerializationError,
    build_decision_audit,
    canonical_json,
    to_json_value,
)


WORKLOAD_ID = "12345678-1234-4234-8234-123456789abc"

PROFILE = "energy-benchmark"

KEY = "equivalent-audit-workload"


# ==================================================
# 1. TEST ENVIRONMENT
# ==================================================

@pytest.fixture
def env():

    now = datetime(
        2026, 11, 25, 9, 30,
        tzinfo=timezone.utc,
    )

    workload = Workload(
        id=WORKLOAD_ID,
        name="serializer-test-workload",
        criticality="flexible",
        status="submitted",
        cpu_millicores=250,
        memory_mib=256,
        allow_delay=True,
        deadline_at=datetime(
            2026, 11, 25, 13, 0,
        ),
        created_at=datetime(
            2026, 11, 25, 9, 0,
        ),
    )

    snapshot = adapt_workload_constraints(

        workload,

        allowed_execution_profiles={PROFILE},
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

    def forecast(hour, intensity):

        start = now.replace(
            hour=hour,
            minute=0,
        )

        return CarbonIntensityForecast(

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

    return SimpleNamespace(

        now=now,

        workload=workload,

        snapshot=snapshot,

        immediate=option("immediate", 0),

        delayed=option("delayed", 1),

        forecasts=[
            forecast(9, 600),
            forecast(10, 300),
        ],

        make_forecast=forecast,
    )


def resolve(
    env,
    *,
    snapshot=None,
    options=None,
    forecasts=None,
    **kwargs,
):

    return build_decision_audit(

        workload_snapshot=(
            env.snapshot
            if snapshot is None
            else snapshot
        ),

        options=(
            [env.immediate, env.delayed]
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
# 2. OBSERVE MODE
# ==================================================

def test_observe_audit(env):

    payload = resolve(env)

    snapshot = payload.evaluation_snapshot

    assert payload.mode == "observe"

    assert payload.decision_status == "observed"

    assert payload.carbon_optimized is True

    assert snapshot["recommendation"] is None

    assert snapshot["recommendation_available"] is False

    assert snapshot["review_required"] is False

    assert (
        snapshot["shadow_candidate"]["candidate_id"]
        == "delayed"
    )

    assert Decimal(
        snapshot["shadow_predicted_reduction_percent"]
    ) == Decimal("50")

    assert (
        snapshot["recommendation_predicted_reduction_percent"]
        is None
    )

    assert payload.execution_authorized is False


# ==================================================
# 3. ADVISE MODE
# ==================================================

def test_advise_audit(env):

    payload = resolve(
        env,
        mode="advise",
    )

    snapshot = payload.evaluation_snapshot

    assert payload.mode == "advise"

    assert payload.decision_status == (
        "carbon_recommendation"
    )

    assert snapshot["recommendation_available"] is True

    assert snapshot["review_required"] is True

    assert (
        snapshot["recommendation"]["candidate_id"]
        == "delayed"
    )

    assert snapshot["recommendation"] == (
        snapshot["shadow_candidate"]
    )

    assert Decimal(
        snapshot["recommendation"]["predicted_emissions_gco2e"]
    ) == Decimal("0.010")

    assert Decimal(
        snapshot["performance_reference"]["predicted_emissions_gco2e"]
    ) == Decimal("0.020")

    assert snapshot["execution_authorized"] is False

    assert snapshot["automatic_actions_enabled"] is False

    assert snapshot["workload_mutation_authorized"] is False


# ==================================================
# 4. DATABASE PAYLOAD AND JSON ROUNDTRIP
# ==================================================

def test_database_payload_compatibility(env):

    payload = resolve(env)

    snapshot = payload.evaluation_snapshot

    assert isinstance(
        payload,
        DecisionAuditPayload,
    )

    assert {
        field.name
        for field in fields(payload)
    } == (
        set(
            SchedulingDecision.__table__.columns.keys()
        ) - {"id", "created_at"}
    )

    assert payload.workload_id == WORKLOAD_ID

    assert payload.schema_version == AUDIT_SCHEMA_VERSION

    assert payload.evidence_origin == AUDIT_EVIDENCE_ORIGIN

    assert snapshot["serializer_policy"] == SERIALIZER_POLICY

    assert payload.eligible_count == 2

    assert payload.rejected_count == 0

    assert payload.scored_count == 2

    assert snapshot["counts"] == {
        "total_candidates": 2,
        "eligible_candidates": 2,
        "rejected_candidates": 0,
        "scored_candidates": 2,
    }

    assert payload.evaluated_at.tzinfo is None

    assert snapshot["evaluated_at"] == (
        "2026-11-25T09:30:00Z"
    )

    assert json.loads(
        canonical_json(snapshot)
    ) == snapshot

    assert (
        snapshot["assumptions"]
        ["provider_authentication_verified"]
        is False
    )

    assert (
        snapshot["assumptions"]
        ["actual_emissions_reduction_verified"]
        is False
    )


# ==================================================
# 5. DETERMINISTIC SERIALIZATION
# ==================================================

def test_input_order_independent(env):

    first = resolve(env)

    second = resolve(

        env,

        options=iter([
            env.delayed,
            env.immediate,
        ]),

        forecasts=reversed(env.forecasts),
    )

    assert first == second

    assert canonical_json(
        first.evaluation_snapshot
    ) == canonical_json(
        second.evaluation_snapshot
    )


# ==================================================
# 6. MISSING FORECAST EVIDENCE
# ==================================================

def test_forecast_outage_audit(env):

    payload = resolve(

        env,

        forecasts=[],

        mode="advise",
    )

    snapshot = payload.evaluation_snapshot

    assert payload.scored_count == 0

    assert payload.carbon_optimized is False

    assert payload.decision_status == (
        "reference_recommendation"
    )

    assert (
        snapshot["recommendation"]["candidate_id"]
        == "immediate"
    )

    assert (
        snapshot["recommendation"]["predicted_emissions_gco2e"]
        is None
    )

    assert (
        snapshot["carbon_comparison_available"]
        is False
    )


# ==================================================
# 7. UNAVAILABLE DECISION
# ==================================================

def test_empty_candidates(env):

    payload = resolve(

        env,

        options=[],

        mode="advise",
    )

    snapshot = payload.evaluation_snapshot

    assert payload.decision_status == "unavailable"

    assert payload.eligible_count == 0

    assert snapshot["recommendation"] is None

    assert snapshot["shadow_candidate"] is None

    assert snapshot["candidate_evaluations"] == []

    assert payload.execution_authorized is False


# ==================================================
# 8. HISTORICAL WORKLOAD LABEL
# ==================================================

def test_historical_workload_audit(env):

    env.workload.status = "succeeded"

    snapshot = adapt_workload_constraints(

        env.workload,

        allowed_execution_profiles={PROFILE},
    )

    payload = resolve(
        env,
        snapshot=snapshot,
    )

    audit = payload.evaluation_snapshot

    assert audit["historical_analysis_only"] is True

    assert (
        audit["workload"]["original_status"]
        == "succeeded"
    )

    assert payload.execution_authorized is False


# ==================================================
# 9. ORIGINAL AND EFFECTIVE CONSTRAINTS
# ==================================================

def test_standard_criticality_audit(env):

    env.workload.criticality = "standard"

    snapshot = adapt_workload_constraints(

        env.workload,

        allowed_execution_profiles={PROFILE},
    )

    payload = resolve(
        env,
        snapshot=snapshot,
    )

    workload = payload.evaluation_snapshot["workload"]

    assert workload["original_criticality"] == "standard"

    assert workload["original_allow_delay"] is True

    assert workload["criticality_mapped"] is True

    assert workload["delay_permission_restricted"] is True

    effective = workload["effective_constraints"]

    assert effective["criticality"] == "critical"

    assert effective["allow_delay"] is False

    assert effective["deadline_at"] == (
        "2026-11-25T13:00:00Z"
    )

    assert payload.carbon_optimized is False


# ==================================================
# 10. REJECTED CANDIDATE EVIDENCE
# ==================================================

def test_rejected_candidate_preserved(env):

    rejected = replace(

        env.delayed,

        equivalence_key=None,
    )

    payload = resolve(

        env,

        options=[
            env.immediate,
            rejected,
        ],
    )

    assert payload.rejected_count == 1

    candidates = payload.evaluation_snapshot[
        "candidate_evaluations"
    ]

    item = next(

        candidate

        for candidate in candidates

        if not candidate["eligible"]
    )

    assert item["rejection_reasons"] == [
        "workload_equivalence_not_confirmed"
    ]

    assert (
        item["summary"]["predicted_emissions_gco2e"]
        is None
    )


# ==================================================
# 11. COMPLETE FORECAST AND ENERGY PROVENANCE
# ==================================================

def test_all_forecast_inputs_preserved(env):

    unused = env.make_forecast(11, 200)

    payload = resolve(

        env,

        forecasts=[
            *env.forecasts,
            unused,
        ],
    )

    snapshot = payload.evaluation_snapshot

    forecasts = snapshot[
        "evaluation_inputs"
    ]["forecasts"]

    assert len(forecasts) == 3

    assert to_json_value(unused) in forecasts

    item = next(

        candidate

        for candidate in snapshot[
            "candidate_evaluations"
        ]

        if candidate["summary"]["candidate_id"]
        == "delayed"
    )

    energy = item["option"]["energy_estimate"]

    assert energy["energy_scope"] == "whole_device"

    assert energy["source"] == "synthetic_energy_model"

    assert energy["estimated_energy_joules"] == "120"

    window = item["window_forecast"]

    assert window["coverage_seconds"] == 60

    assert len(window["forecasts"]) == 1


# ==================================================
# 12. DECIMAL PRECISION
# ==================================================

def test_decimal_precision_preserved():

    value = Decimal(
        "0.005564572777777777777777777777777777777778"
    )

    encoded = to_json_value(value)

    assert isinstance(encoded, str)

    assert Decimal(encoded) == value


# ==================================================
# 13. TIMEZONE NORMALIZATION
# ==================================================

def test_timezone_normalized():

    ist = timezone(
        timedelta(hours=5, minutes=30)
    )

    value = datetime(
        2026, 11, 25, 15, 0,
        tzinfo=ist,
    )

    assert to_json_value(value) == (
        "2026-11-25T09:30:00Z"
    )


# ==================================================
# 14. DETERMINISTIC COLLECTION SERIALIZATION
# ==================================================

def test_set_serialization():

    assert to_json_value({

        "profiles": frozenset({
            "smoke",
            "energy-benchmark",
        }),

    }) == {

        "profiles": [
            "energy-benchmark",
            "smoke",
        ],
    }


# ==================================================
# 15. INVALID JSON VALUE PROTECTION
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        Decimal("NaN"),
        Decimal("Infinity"),
        object(),
        {1: "invalid-key"},
        datetime(2026, 11, 25, 9, 30),
    ],
)
def test_invalid_json_value_rejected(value):

    with pytest.raises(DecisionSerializationError):

        to_json_value(value)


# ==================================================
# 16. INVALID EVALUATION INPUTS
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("options", None),
        ("options", [None]),
        ("forecasts", None),
        ("forecasts", [None]),
    ],
)
def test_invalid_evaluation_inputs(env, field, value):

    arguments = {

        "workload_snapshot": env.snapshot,

        "options": [
            env.immediate,
            env.delayed,
        ],

        "forecasts": env.forecasts,

        "as_of": env.now,

        "workload_equivalence_key": KEY,
    }

    arguments[field] = value

    with pytest.raises(DecisionSerializationError):

        build_decision_audit(**arguments)


# ==================================================
# 17. INVALID WORKLOAD SNAPSHOT
# ==================================================

def test_invalid_workload_snapshot(env):

    with pytest.raises(DecisionSerializationError):

        build_decision_audit(

            workload_snapshot=None,

            options=[],

            forecasts=[],

            as_of=env.now,

            workload_equivalence_key=KEY,
        )


# ==================================================
# 18. ENFORCEMENT PROTECTION
# ==================================================

def test_enforce_blocked_before_evaluation(env):

    def forbidden():

        pytest.fail(
            "Enforce must not consume scheduling inputs."
        )

        yield env.immediate

    with pytest.raises(EnforcementDisabledError):

        resolve(

            env,

            mode="enforce",

            options=forbidden(),
        )


# ==================================================
# 19. THRESHOLD VALIDATION
# ==================================================

def test_invalid_threshold_rejected(env):

    with pytest.raises(SchedulingConstraintError):

        resolve(

            env,

            minimum_improvement_percent="-1",
        )


# ==================================================
# 20. SNAPSHOT COPY ISOLATION
# ==================================================

def test_independent_snapshot_copies(env):

    first = resolve(env)

    second = resolve(env)

    first.evaluation_snapshot["counts"][
        "eligible_candidates"
    ] = 999

    assert second.evaluation_snapshot["counts"][
        "eligible_candidates"
    ] == 2

    assert first.eligible_count == 2

    assert second.eligible_count == 2

    assert env.snapshot.constraints.cpu_millicores == 250
