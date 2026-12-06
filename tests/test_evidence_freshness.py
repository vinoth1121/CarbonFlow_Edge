"""
Tests for CarbonFlow-Edge evidence freshness.

All evidence is synthetic.
No live database or provider requests.
"""

from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.app.models.workload import Workload

from backend.app.services.workload_constraint_adapter import (
    adapt_workload_constraints,
)

from backend.app.services.scheduling_constraints import (
    SchedulingNode,
    ExecutionCandidate,
    SchedulingConstraintError,
)

from backend.app.services.which_scheduler import (
    ProfileEnergyEstimate,
    WhichProfileOption,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.decision_serializer import (
    build_decision_audit,
)

from backend.app.services.decision_persistence import (
    StoredDecision,
    DecisionNotFound,
)

from backend.app.services import evidence_freshness as service

from backend.app.services.evidence_freshness import (
    EVIDENCE_POLICY,
    MAX_DECISION_AGE,
    assess_evidence_freshness,
    read_evidence_freshness,
)


WORKLOAD_ID = "12345678-1234-4234-8234-123456789abc"

DECISION_ID = "22345678-1234-4234-8234-123456789abc"

PROFILE = "energy-benchmark"

KEY = "synthetic-freshness-test"


# ==================================================
# 1. REAL SERIALIZER-BASED TEST FIXTURE
# ==================================================

@pytest.fixture
def env():

    now = datetime(

        2026, 11, 26, 9, 30, 0, 123456,

        tzinfo=timezone.utc,
    )

    workload = Workload(

        id=WORKLOAD_ID,

        name="freshness-test-workload",

        criticality="flexible",

        status="submitted",

        cpu_millicores=250,

        memory_mib=256,

        allow_delay=True,

        deadline_at=datetime(
            2026, 11, 26, 13, 0,
        ),
    )

    snapshot = adapt_workload_constraints(

        workload,

        allowed_execution_profiles={PROFILE},
    )

    node = SchedulingNode(

        node_name="synthetic-freshness-node",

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

    options = [

        WhichProfileOption(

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

        for identifier, delay in [

            ("immediate", 0),

            ("delayed", 1),
        ]
    ]

    forecasts = []

    for hour, intensity in [(9, 600), (10, 300)]:

        start = now.replace(

            hour=hour,

            minute=0,

            second=0,

            microsecond=0,
        )

        forecasts.append(

            CarbonIntensityForecast(

                region="IN-SO",

                source="synthetic_forecast",

                carbon_intensity_gco2e_per_kwh=(
                    Decimal(str(intensity))
                ),

                issued_at=now.replace(

                    hour=8,

                    minute=0,

                    second=0,

                    microsecond=0,
                ),

                valid_from=start,

                valid_until=(
                    start + timedelta(hours=1)
                ),

                forecast_method="provider_forecast",
            )
        )

    def build(
        mode="advise",
        with_forecasts=True,
    ):

        payload = build_decision_audit(

            workload_snapshot=snapshot,

            options=options,

            forecasts=(
                forecasts if with_forecasts else []
            ),

            as_of=now,

            workload_equivalence_key=KEY,

            mode=mode,
        )

        values = asdict(payload)

        values["evaluated_at"] = (
            now.replace(
                tzinfo=None,
                microsecond=0,
            )
        )

        return StoredDecision(

            **values,

            id=DECISION_ID,

            created_at=now.replace(
                tzinfo=None,
                microsecond=0,
            ),
        )

    return SimpleNamespace(

        now=now,

        checked_at=now + timedelta(minutes=1),

        build=build,
    )


# ==================================================
# 2. FRESH BUT UNTRUSTED EVIDENCE
# ==================================================

def test_fresh_reproducible_evidence(env):

    result = assess_evidence_freshness(

        env.build(),

        env.checked_at,
    )

    assert result.policy == EVIDENCE_POLICY

    assert result.audit_consistent is True

    assert result.decision_timestamp_valid is True

    assert result.decision_fresh is True

    assert result.decision_age_seconds == 60

    assert result.candidate_id_for_review == "delayed"

    assert result.planned_start_not_past is True

    assert result.forecast_window_reproduced is True

    assert result.forecast_fresh is True

    assert result.provider_authenticated is False

    assert result.energy_model_qualified is False

    assert result.trusted_evidence_verified is False

    assert result.execution_authorized is False

    assert result.status == "blocked"

    assert result.dry_run is True

    assert result.blocker_count == 4


# ==================================================
# 3. DECISION AGE BOUNDARY
# ==================================================

@pytest.mark.parametrize(
    "extra_microseconds,fresh",
    [
        (0, True),
        (1, False),
    ],
)
def test_decision_age_boundary(
    env,
    extra_microseconds,
    fresh,
):

    checked_at = (

        env.now

        + MAX_DECISION_AGE

        + timedelta(
            microseconds=extra_microseconds
        )
    )

    result = assess_evidence_freshness(

        env.build(),

        checked_at,
    )

    assert result.decision_fresh is fresh

    assert (
        "decision_expired" in result.blockers
    ) is (not fresh)

    assert result.execution_authorized is False


# ==================================================
# 4. PLANNED START IN THE PAST
# ==================================================

def test_planned_start_in_past(env):

    result = assess_evidence_freshness(

        env.build(),

        env.now + timedelta(
            hours=1,
            seconds=1,
        ),
    )

    assert result.planned_start_not_past is False

    assert "planned_start_in_past" in result.blockers

    assert result.execution_authorized is False


# ==================================================
# 5. FUTURE EVALUATION TIMESTAMP
# ==================================================

def test_future_decision_timestamp(env):

    result = assess_evidence_freshness(

        env.build(),

        env.now - timedelta(seconds=1),
    )

    assert result.decision_fresh is False

    assert "decision_timestamp_in_future" in (
        result.blockers
    )


# ==================================================
# 6. INVALID CHECK TIME
# ==================================================

def test_naive_check_timestamp_rejected(env):

    with pytest.raises(SchedulingConstraintError):

        assess_evidence_freshness(

            env.build(),

            env.checked_at.replace(tzinfo=None),
        )


# ==================================================
# 7. OBSERVE MODE
# ==================================================

def test_observe_has_no_recommendation(env):

    result = assess_evidence_freshness(

        env.build(mode="observe"),

        env.checked_at,
    )

    assert result.audit_consistent is True

    assert result.candidate_id_for_review is None

    assert result.forecast_window_reproduced is False

    assert "no_recommendation_available" in (
        result.blockers
    )

    assert result.execution_authorized is False


# ==================================================
# 8. MISSING FORECAST WINDOW
# ==================================================

def test_missing_forecast_window(env):

    result = assess_evidence_freshness(

        env.build(with_forecasts=False),

        env.checked_at,
    )

    assert result.forecast_window_reproduced is False

    assert result.forecast_fresh is False

    assert "forecast_window_missing" in (
        result.blockers
    )

    assert result.execution_authorized is False


# ==================================================
# 9. INCONSISTENT RECORDED EVIDENCE
# ==================================================

@pytest.mark.parametrize(
    "case",
    [
        "changed_forecast",
        "missing_forecasts",
        "changed_window",
        "invalid_forecast_source",
        "changed_recommendation_summary",
    ],
)
def test_modified_evidence_blocked(env, case):

    record = env.build()

    snapshot = record.evaluation_snapshot

    selected = next(

        item

        for item in snapshot["candidate_evaluations"]

        if item["summary"]["candidate_id"]
        == "delayed"
    )

    forecasts = snapshot[
        "evaluation_inputs"
    ]["forecasts"]

    if case == "changed_forecast":

        for forecast in forecasts:

            forecast[
                "carbon_intensity_gco2e_per_kwh"
            ] = "999"

    elif case == "missing_forecasts":

        forecasts.clear()

    elif case == "changed_window":

        selected["window_forecast"][
            "coverage_seconds"
        ] = 999

    elif case == "invalid_forecast_source":

        forecasts[0]["source"] = ""

    elif case == "changed_recommendation_summary":

        selected["summary"][
            "estimated_runtime_seconds"
        ] = 999

    result = assess_evidence_freshness(

        record,

        env.checked_at,
    )

    assert result.forecast_window_reproduced is False

    assert result.forecast_fresh is False

    assert result.execution_authorized is False

    if case == "changed_recommendation_summary":

        assert "recommendation_evidence_invalid" in (
            result.blockers
        )

    else:

        assert "forecast_window_not_reproducible" in (
            result.blockers
        )


# ==================================================
# 10. STALE FORECAST EVIDENCE
# ==================================================

def test_stale_forecast_evidence(env):

    result = assess_evidence_freshness(

        env.build(),

        env.now + timedelta(hours=7),
    )

    # Original calculation is still reproducible.
    # Its evidence is no longer fresh.

    assert result.forecast_window_reproduced is True

    assert result.forecast_fresh is False

    assert result.decision_fresh is False

    assert "forecast_evidence_stale" in (
        result.blockers
    )

    assert result.execution_authorized is False


# ==================================================
# 11. INCONSISTENT AUDIT SNAPSHOT
# ==================================================

def test_inconsistent_audit(env):

    record = env.build()

    record.evaluation_snapshot[
        "execution_authorized"
    ] = True

    result = assess_evidence_freshness(

        record,

        env.checked_at,
    )

    assert result.audit_consistent is False

    assert result.decision_fresh is False

    assert result.forecast_window_reproduced is False

    assert "audit_snapshot_inconsistent" in (
        result.blockers
    )

    assert result.execution_authorized is False


# ==================================================
# 12. READ-ONLY PERSISTENT LOOKUP
# ==================================================

def test_read_only_lookup(env, monkeypatch):

    record = env.build()

    original = asdict(record)

    def lookup(identifier):

        assert identifier == DECISION_ID

        return record

    monkeypatch.setattr(
        service,
        "get_decision",
        lookup,
    )

    result = read_evidence_freshness(
        DECISION_ID
    )

    assert result.decision_id == DECISION_ID

    assert result.execution_authorized is False

    assert asdict(record) == original


# ==================================================
# 13. FUTURE CREATION TIMESTAMP
# ==================================================

def test_future_creation_timestamp(env):

    record = replace(

        env.build(),

        created_at=(

            env.checked_at

            + timedelta(hours=1)

        ).replace(tzinfo=None),
    )

    result = assess_evidence_freshness(

        record,

        env.checked_at,
    )

    assert result.decision_fresh is False

    assert "creation_timestamp_in_future" in (
        result.blockers
    )


# ==================================================
# 14. DATABASE AND JSON TIMESTAMP MISMATCH
# ==================================================

def test_recorded_timestamp_mismatch(env):

    record = env.build()

    record.evaluation_snapshot[
        "evaluated_at"
    ] = "2026-11-26T09:31:00Z"

    result = assess_evidence_freshness(

        record,

        env.checked_at,
    )

    assert result.decision_timestamp_valid is False

    assert result.decision_fresh is False

    assert result.forecast_window_reproduced is False

    assert "decision_timestamp_invalid" in (
        result.blockers
    )


# ==================================================
# 15. MISSING PERSISTENT DECISION
# ==================================================

def test_missing_decision(monkeypatch):

    def missing(identifier):

        raise DecisionNotFound(
            "Scheduling decision not found."
        )

    monkeypatch.setattr(
        service,
        "get_decision",
        missing,
    )

    with pytest.raises(DecisionNotFound):

        read_evidence_freshness(DECISION_ID)
