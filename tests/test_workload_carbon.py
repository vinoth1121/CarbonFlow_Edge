
"""
CarbonFlow-Edge workload carbon integration tests.

Uses isolated in-memory SQLite storage.

No production MySQL records, Kubernetes resources or
external carbon intensity services are accessed.
"""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import sessionmaker

from backend.app.models.workload import Workload

from backend.app.models.workload_run import WorkloadRun

from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.services import workload_carbon

from backend.app.services.carbon_emissions import (
    CarbonCalculationError,
)

from backend.app.services.workload_carbon import (
    WorkloadCarbonError,
    WorkloadCarbonNotFound,
    estimate_run_carbon,
)


# ==================================================
# 1. ISOLATED DATABASE ENVIRONMENT
# ==================================================

@pytest.fixture
def environment(monkeypatch):

    engine = create_engine(
        "sqlite:///:memory:"
    )

    Workload.__table__.create(engine)

    WorkloadRun.__table__.create(engine)

    WorkloadEnergyMeasurement.__table__.create(
        engine
    )

    Session = sessionmaker(bind=engine)

    workload_id = str(uuid4())
    run_id = str(uuid4())
    measurement_id = str(uuid4())
    job_uid = str(uuid4())
    pod_uid = str(uuid4())

    job_name = f"carbonflow-{workload_id}"

    started_at = datetime(
        2026, 11, 24,
        12, 0, 0,
    )

    finished_at = datetime(
        2026, 11, 24,
        12, 2, 0,
    )

    with Session() as db:

        workload = Workload(

            id=workload_id,

            name="Carbon Estimation Test",

            criticality="flexible",

            status="succeeded",

            cpu_millicores=250,

            memory_mib=64,

            allow_delay=False,

            created_at=started_at,
        )

        db.add(workload)

        db.flush()

        run = WorkloadRun(

            id=run_id,

            workload_id=workload_id,

            attempt=1,

            execution_profile="energy-benchmark",

            namespace="carbonflow-jobs",

            job_name=job_name,

            kubernetes_uid=job_uid,

            status="succeeded",

            submitted_at=started_at,

            started_at=started_at,

            finished_at=finished_at,
        )

        db.add(run)

        db.flush()

        measurement = WorkloadEnergyMeasurement(

            id=measurement_id,

            workload_run_id=run_id,

            pod_uid=pod_uid,

            pod_name=f"{job_name}-test",

            namespace="carbonflow-jobs",

            node_name="test-node",

            source="Kepler / Intel RAPL",

            measurement_method=(
                "observed_counter_delta"
            ),

            energy_scope="attributed_cpu_package",

            energy_zone="package",

            observed_energy_joules=(
                Decimal("40.064924")
            ),

            observed_average_power_watts=(
                Decimal("0.381571")
            ),

            first_counter_joules=(
                Decimal("4.969708")
            ),

            last_counter_joules=(
                Decimal("45.034632")
            ),

            execution_duration_seconds=(
                Decimal("120")
            ),

            observed_duration_seconds=(
                Decimal("105")
            ),

            coverage_percent=Decimal("87.5"),

            sample_count=8,

            largest_sample_gap_seconds=(
                Decimal("15")
            ),

            unobserved_start_seconds=(
                Decimal("12.406")
            ),

            unobserved_end_seconds=(
                Decimal("2.594")
            ),

            extrapolated=False,

            started_at=started_at,

            finished_at=finished_at,
        )

        db.add(measurement)

        db.commit()

    monkeypatch.setattr(

        workload_carbon,

        "SessionLocal",

        Session,
    )

    try:

        yield SimpleNamespace(

            Session=Session,

            workload_id=workload_id,

            run_id=run_id,

            measurement_id=measurement_id,

            pod_uid=pod_uid,

            started_at=started_at,
        )

    finally:

        engine.dispose()


# ==================================================
# 2. DATABASE SNAPSHOT
# ==================================================

def measurement_snapshot(environment):

    with environment.Session() as db:

        measurement = db.get(

            WorkloadEnergyMeasurement,

            environment.measurement_id,
        )

        return {

            column.name: getattr(
                measurement,
                column.name,
            )

            for column in
            WorkloadEnergyMeasurement.__table__.columns
        }


# ==================================================
# 3. VALID CARBON ESTIMATION
# ==================================================

def test_estimate_stored_energy(environment):

    result = estimate_run_carbon(

        environment.run_id,

        "500",
    )

    assert result.measurement_id == (
        environment.measurement_id
    )

    assert result.workload_id == (
        environment.workload_id
    )

    assert result.workload_run_id == (
        environment.run_id
    )

    assert result.pod_uid == (
        environment.pod_uid
    )

    assert result.energy_source == (
        "Kepler / Intel RAPL"
    )

    assert result.energy_scope == (
        "attributed_cpu_package"
    )

    assert result.emissions_scope == (
        "observed_attributed_cpu_package"
    )

    assert result.coverage_percent == (
        Decimal("87.5")
    )

    assert result.sample_count == 8

    assert result.extrapolated is False

    assert result.carbon_intensity_source == (
        "caller_supplied"
    )

    assert result.carbon_intensity_kind == (
        "hypothetical_scenario"
    )

    assert result.grid_intensity_verified is False

    assert result.started_at == (
        environment.started_at.replace(
            tzinfo=timezone.utc
        )
    )

    assert result.calculation.observed_energy_joules == (
        Decimal("40.064924")
    )

    assert (
        result.calculation
        .estimated_emissions_gco2e
        .quantize(Decimal("0.000000000001"))
    ) == Decimal("0.005564572778")


# ==================================================
# 4. READ-ONLY SCENARIO CALCULATION
# ==================================================

def test_multiple_scenarios_do_not_modify_energy(
    environment,
):

    before = measurement_snapshot(
        environment
    )

    first = estimate_run_carbon(

        environment.run_id,

        "250",
    )

    second = estimate_run_carbon(

        environment.run_id,

        "500",
    )

    assert first.measurement_id == (
        second.measurement_id
    )

    assert (
        second.calculation
        .estimated_emissions_gco2e
        .quantize(Decimal("0.000000000001"))
    ) == (
        first.calculation
        .estimated_emissions_gco2e
        * Decimal("2")
    ).quantize(
        Decimal("0.000000000001")
    )

    after = measurement_snapshot(
        environment
    )

    assert before == after

    with environment.Session() as db:

        count = db.scalar(

            select(func.count())

            .select_from(
                WorkloadEnergyMeasurement
            )
        )

        assert count == 1


# ==================================================
# 5. ZERO CARBON INTENSITY SCENARIO
# ==================================================

def test_zero_intensity_scenario(environment):

    result = estimate_run_carbon(

        environment.run_id,

        "0",
    )

    assert result.calculation.estimated_emissions_gco2e == (
        Decimal("0")
    )

    assert result.grid_intensity_verified is False


# ==================================================
# 6. MISSING WORKLOAD RUN
# ==================================================

def test_unknown_workload_run(environment):

    with pytest.raises(
        WorkloadCarbonNotFound
    ):

        estimate_run_carbon(

            str(uuid4()),

            "500",
        )


# ==================================================
# 7. MISSING ENERGY MEASUREMENT
# ==================================================

def test_missing_energy_measurement(environment):

    with environment.Session() as db:

        measurement = db.get(

            WorkloadEnergyMeasurement,

            environment.measurement_id,
        )

        db.delete(measurement)

        db.commit()

    with pytest.raises(
        WorkloadCarbonNotFound
    ):

        estimate_run_carbon(

            environment.run_id,

            "500",
        )


# ==================================================
# 8. INVALID RUN IDENTIFIER
# ==================================================

def test_invalid_run_identifier(environment):

    with pytest.raises(
        WorkloadCarbonError
    ):

        estimate_run_carbon(

            "not-a-uuid",

            "500",
        )


# ==================================================
# 9. INVALID CARBON INTENSITY
# ==================================================

@pytest.mark.parametrize(

    "intensity",

    [
        "-1",
        "NaN",
        "Infinity",
    ],
)
def test_invalid_carbon_intensity(

    environment,

    intensity,
):

    with pytest.raises(
        CarbonCalculationError
    ):

        estimate_run_carbon(

            environment.run_id,

            intensity,
        )


# ==================================================
# 10. INELIGIBLE EXECUTION
# ==================================================

def test_reject_running_execution(environment):

    with environment.Session() as db:

        run = db.get(

            WorkloadRun,

            environment.run_id,
        )

        run.status = "running"

        db.commit()

    with pytest.raises(
        WorkloadCarbonError
    ):

        estimate_run_carbon(

            environment.run_id,

            "500",
        )


# ==================================================
# 11. INVALID MEASUREMENT QUALITY
# ==================================================

@pytest.mark.parametrize(

    "field,value",

    [
        ("extrapolated", True),

        ("coverage_percent", Decimal("50")),

        ("sample_count", 2),

        ("energy_scope", "whole_device"),
    ],
)
def test_reject_invalid_measurement(

    environment,

    field,

    value,
):

    with environment.Session() as db:

        measurement = db.get(

            WorkloadEnergyMeasurement,

            environment.measurement_id,
        )

        setattr(

            measurement,

            field,

            value,
        )

        db.commit()

    with pytest.raises(
        WorkloadCarbonError
    ):

        estimate_run_carbon(

            environment.run_id,

            "500",
        )
