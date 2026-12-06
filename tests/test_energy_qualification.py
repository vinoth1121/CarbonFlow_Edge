"""Tests for CarbonFlow-Edge energy measurement qualification."""

from contextlib import nullcontext
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.services import energy_qualification as service

from backend.app.services.energy_qualification import (
    QUALIFICATION_POLICY,
    MODEL_BLOCKERS,
    EnergyQualificationNotFound,
    assess_energy_measurement,
    read_energy_qualification,
)


MEASUREMENT_ID = "12345678-1234-4234-8234-123456789abc"

RUN_ID = "22345678-1234-4234-8234-123456789abc"

WORKLOAD_ID = "32345678-1234-4234-8234-123456789abc"


# ==================================================
# 1. ISOLATED MEASUREMENT FIXTURE
# ==================================================

@pytest.fixture
def env():

    started = datetime(
        2026, 11, 24, 23, 23, 35
    )

    finished = started + timedelta(seconds=120)

    workload = Workload(

        id=WORKLOAD_ID,

        name="energy-qualification-test",

        criticality="flexible",

        status="succeeded",

        cpu_millicores=250,

        memory_mib=64,

        allow_delay=False,

        created_at=started,
    )

    run = WorkloadRun(

        id=RUN_ID,

        workload_id=WORKLOAD_ID,

        attempt=1,

        execution_profile="energy-benchmark",

        namespace="carbonflow-jobs",

        job_name="synthetic-energy-benchmark",

        kubernetes_uid=(
            "42345678-1234-4234-8234-123456789abc"
        ),

        status="succeeded",

        submitted_at=started,

        started_at=started,

        finished_at=finished + timedelta(seconds=3),
    )

    measurement = WorkloadEnergyMeasurement(

        id=MEASUREMENT_ID,

        workload_run_id=RUN_ID,

        pod_uid=(
            "52345678-1234-4234-8234-123456789abc"
        ),

        pod_name="synthetic-benchmark-pod",

        namespace="carbonflow-jobs",

        node_name="synthetic-test-node",

        source="Kepler / Intel RAPL",

        measurement_method="observed_counter_delta",

        energy_scope="attributed_cpu_package",

        energy_zone="package",

        observed_energy_joules=Decimal("40.064924"),

        observed_average_power_watts=Decimal("0.381571"),

        first_counter_joules=Decimal("4.969708"),

        last_counter_joules=Decimal("45.034632"),

        execution_duration_seconds=Decimal("120.000"),

        observed_duration_seconds=Decimal("105.000"),

        sample_count=8,

        coverage_percent=Decimal("87.50"),

        largest_sample_gap_seconds=Decimal("15.000"),

        unobserved_start_seconds=Decimal("12.406"),

        unobserved_end_seconds=Decimal("2.594"),

        extrapolated=False,

        started_at=started,

        finished_at=finished,

        created_at=finished + timedelta(minutes=15),
    )

    return SimpleNamespace(

        measurement=measurement,

        run=run,

        workload=workload,
    )


def assess(env):

    return assess_energy_measurement(

        env.measurement,

        env.run,

        env.workload,
    )


# ==================================================
# 2. CONSISTENT BUT PARTIAL CPU ENERGY
# ==================================================

def test_partial_cpu_measurement(env):

    result = assess(env)

    assert result.policy == QUALIFICATION_POLICY

    assert result.measurement_consistent is True

    assert result.recognized_provenance is True

    assert result.run_successful is True

    assert result.full_observation_coverage is False

    assert result.consistency_errors == ()

    assert result.observed_energy_joules == (
        Decimal("40.064924")
    )

    assert result.recalculated_energy_joules == (
        Decimal("40.064924")
    )

    assert result.recalculated_coverage_percent == (
        Decimal("87.5")
    )

    assert result.recalculated_average_power_watts.quantize(
        Decimal("0.000001")
    ) == Decimal("0.381571")

    assert result.blocker_count == 5

    assert "whole_device_energy_not_measured" in (
        result.qualification_blockers
    )

    assert "incomplete_observation_coverage" in (
        result.qualification_blockers
    )

    assert set(MODEL_BLOCKERS).issubset(
        result.qualification_blockers
    )

    assert result.usable_for_observed_cpu_research is True

    assert result.provenance_authenticated is False

    assert result.energy_model_qualified is False

    assert result.execution_authorized is False


# ==================================================
# 3. COMPLETE CPU COVERAGE IS NOT WHOLE-DEVICE ENERGY
# ==================================================

def test_complete_cpu_measurement(env):

    measurement = env.measurement

    measurement.observed_duration_seconds = Decimal("120")

    measurement.coverage_percent = Decimal("100")

    measurement.unobserved_start_seconds = Decimal("0")

    measurement.unobserved_end_seconds = Decimal("0")

    measurement.sample_count = 9

    measurement.observed_average_power_watts = (
        Decimal("0.333874")
    )

    result = assess(env)

    assert result.measurement_consistent is True

    assert result.full_observation_coverage is True

    assert result.blocker_count == 4

    assert "incomplete_observation_coverage" not in (
        result.qualification_blockers
    )

    assert "whole_device_energy_not_measured" in (
        result.qualification_blockers
    )

    assert result.energy_model_qualified is False

    assert result.execution_authorized is False


# ==================================================
# 4. CORRUPTED MEASUREMENT AND RELATIONSHIP CHECKS
# ==================================================

@pytest.mark.parametrize(
    "case,expected_error",
    [
        (
            "energy",
            "energy_delta_mismatch",
        ),
        (
            "power",
            "average_power_mismatch",
        ),
        (
            "coverage",
            "coverage_mismatch",
        ),
        (
            "duration_balance",
            "observation_duration_balance_mismatch",
        ),
        (
            "sample_count",
            "invalid_sample_count",
        ),
        (
            "sample_gap",
            "sample_gap_invalid",
        ),
        (
            "average_gap",
            "largest_gap_below_average_gap",
        ),
        (
            "counter_order",
            "counter_order_invalid",
        ),
        (
            "timestamp_duration",
            "timestamp_duration_mismatch",
        ),
        (
            "outside_run",
            "measurement_outside_run",
        ),
        (
            "namespace",
            "namespace_mismatch",
        ),
        (
            "run_id",
            "measurement_run_mismatch",
        ),
        (
            "workload_id",
            "run_workload_mismatch",
        ),
    ],
)
def test_inconsistent_measurement(
    env,
    case,
    expected_error,
):

    measurement = env.measurement

    if case == "energy":

        measurement.observed_energy_joules = Decimal("50")

    elif case == "power":

        measurement.observed_average_power_watts = Decimal("2")

    elif case == "coverage":

        measurement.coverage_percent = Decimal("95")

    elif case == "duration_balance":

        measurement.unobserved_start_seconds = Decimal("0")

    elif case == "sample_count":

        measurement.sample_count = 1

    elif case == "sample_gap":

        measurement.largest_sample_gap_seconds = Decimal("200")

    elif case == "average_gap":

        measurement.largest_sample_gap_seconds = Decimal("5")

    elif case == "counter_order":

        measurement.first_counter_joules = Decimal("100")

    elif case == "timestamp_duration":

        measurement.finished_at += timedelta(seconds=2)

    elif case == "outside_run":

        measurement.started_at -= timedelta(seconds=2)

    elif case == "namespace":

        measurement.namespace = "different-namespace"

    elif case == "run_id":

        measurement.workload_run_id = "different-run"

    elif case == "workload_id":

        env.run.workload_id = "different-workload"

    result = assess(env)

    assert result.measurement_consistent is False

    assert expected_error in result.consistency_errors

    assert "measurement_consistency_failed" in (
        result.qualification_blockers
    )

    assert result.usable_for_observed_cpu_research is False

    assert result.energy_model_qualified is False

    assert result.execution_authorized is False


# ==================================================
# 5. INVALID NUMERIC EVIDENCE
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        True,
        Decimal("NaN"),
        None,
    ],
)
def test_invalid_numeric_evidence(env, value):

    env.measurement.observed_energy_joules = value

    result = assess(env)

    assert result.measurement_consistent is False

    assert "invalid_numeric:observed_energy_joules" in (
        result.consistency_errors
    )

    assert result.observed_energy_joules is None

    assert result.energy_model_qualified is False

    assert result.execution_authorized is False


# ==================================================
# 6. UNSUCCESSFUL EXECUTION
# ==================================================

def test_failed_run(env):

    env.run.status = "failed"

    result = assess(env)

    assert result.run_successful is False

    assert "workload_run_not_successful" in (
        result.qualification_blockers
    )

    assert result.usable_for_observed_cpu_research is False

    assert result.execution_authorized is False


# ==================================================
# 7. UNKNOWN MEASUREMENT PROVENANCE
# ==================================================

def test_unknown_source(env):

    env.measurement.source = "unrecognized-energy-source"

    result = assess(env)

    assert result.recognized_provenance is False

    assert "unsupported_measurement_provenance" in (
        result.qualification_blockers
    )

    assert result.usable_for_observed_cpu_research is False

    assert result.provenance_authenticated is False


# ==================================================
# 8. UNSUPPORTED WHOLE-DEVICE CLAIM
# ==================================================

def test_unsupported_whole_device_claim(env):

    env.measurement.energy_scope = "whole_device"

    result = assess(env)

    assert result.recognized_provenance is False

    assert "whole_device_measurement_not_supported" in (
        result.qualification_blockers
    )

    assert result.energy_model_qualified is False

    assert result.execution_authorized is False


# ==================================================
# 9. READ-ONLY DATABASE LOOKUP
# ==================================================

def test_read_only_lookup(env, monkeypatch):

    objects = {
        (WorkloadEnergyMeasurement, MEASUREMENT_ID):
            env.measurement,

        (WorkloadRun, RUN_ID):
            env.run,

        (Workload, WORKLOAD_ID):
            env.workload,
    }

    before = {

        column.name: getattr(
            env.measurement,
            column.name,
        )

        for column in (
            WorkloadEnergyMeasurement.__table__.columns
        )
    }

    fake_db = SimpleNamespace(
        get=lambda model, identifier:
            objects.get((model, identifier))
    )

    monkeypatch.setattr(

        service,

        "SessionLocal",

        lambda: nullcontext(fake_db),
    )

    result = read_energy_qualification(
        MEASUREMENT_ID
    )

    assert result.measurement_consistent is True

    assert result.measurement_id == MEASUREMENT_ID

    after = {

        column.name: getattr(
            env.measurement,
            column.name,
        )

        for column in (
            WorkloadEnergyMeasurement.__table__.columns
        )
    }

    assert before == after

    assert result.execution_authorized is False


# ==================================================
# 10. MISSING MEASUREMENT
# ==================================================

def test_missing_measurement(monkeypatch):

    fake_db = SimpleNamespace(
        get=lambda model, identifier: None
    )

    monkeypatch.setattr(

        service,

        "SessionLocal",

        lambda: nullcontext(fake_db),
    )

    with pytest.raises(
        EnergyQualificationNotFound,
        match="Energy measurement not found",
    ):

        read_energy_qualification(MEASUREMENT_ID)


# ==================================================
# 11. MISSING WORKLOAD-RUN RELATIONSHIP
# ==================================================

def test_missing_run(env, monkeypatch):

    def lookup(model, identifier):

        if model is WorkloadEnergyMeasurement:
            return env.measurement

        return None

    fake_db = SimpleNamespace(get=lookup)

    monkeypatch.setattr(

        service,

        "SessionLocal",

        lambda: nullcontext(fake_db),
    )

    with pytest.raises(
        EnergyQualificationNotFound,
        match="Associated workload run not found",
    ):

        read_energy_qualification(MEASUREMENT_ID)
