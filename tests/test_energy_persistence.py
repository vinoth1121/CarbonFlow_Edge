
"""
CarbonFlow-Edge energy persistence tests.

Uses an isolated in-memory SQLite database.
Kubernetes and Prometheus services are mocked.
No production database records are modified.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.app.models.workload import Workload

from backend.app.models.workload_run import WorkloadRun

from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.services import energy_persistence


@pytest.fixture
def environment(monkeypatch):

    engine = create_engine(
        "sqlite:///:memory:"
    )

    Workload.__table__.create(engine)

    WorkloadRun.__table__.create(engine)

    WorkloadEnergyMeasurement.__table__.create(engine)

    Session = sessionmaker(bind=engine)

    workload_id = str(uuid4())

    run_id = str(uuid4())

    job_uid = str(uuid4())

    pod_uid = str(uuid4())

    job_name = f"carbonflow-{workload_id}"

    pod_name = f"{job_name}-test"

    started_at = datetime(
        2026, 11, 24,
        12, 0, 0,
        tzinfo=timezone.utc,
    )

    finished_at = datetime(
        2026, 11, 24,
        12, 2, 0,
        tzinfo=timezone.utc,
    )

    with Session() as db:

        workload = Workload(
            id=workload_id,
            name="CarbonFlow Energy Benchmark",
            criticality="flexible",
            status="succeeded",
            cpu_millicores=250,
            memory_mib=64,
            allow_delay=False,
            created_at=started_at.replace(tzinfo=None),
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
            submitted_at=started_at.replace(tzinfo=None),
            started_at=started_at.replace(tzinfo=None),
            finished_at=finished_at.replace(tzinfo=None),
        )

        db.add(run)

        db.commit()

    identity = SimpleNamespace(
        job_uid=job_uid,
        job_name=job_name,
        pod_uid=pod_uid,
        pod_name=pod_name,
        namespace="carbonflow-jobs",
        node_name="test-node",
        container_name="energy-benchmark",
        phase="Succeeded",
        exit_code=0,
        started_at=started_at,
        finished_at=finished_at,
    )

    report = {
        "source": "Kepler / Intel RAPL",
        "pod_uid": pod_uid,
        "pod_name": pod_name,
        "namespace": "carbonflow-jobs",
        "node": "test-node",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "method": "observed_counter_delta",
        "energy_zone": "package",
        "energy_scope": "attributed_cpu_package",
        "execution_duration_seconds": 120.0,
        "observed_duration_seconds": 105.0,
        "sample_count": 8,
        "coverage_percent": 87.5,
        "largest_sample_gap_seconds": 15.0,
        "unobserved_start_seconds": 12.406,
        "unobserved_end_seconds": 2.594,
        "first_counter_joules": 4.969708,
        "last_counter_joules": 45.034632,
        "observed_energy_joules": 40.064924,
        "observed_average_power_watts": 0.381571,
        "counter_resets": 0,
        "extrapolated": False,
    }

    lookup = Mock(return_value=identity)

    telemetry = Mock(return_value=report)

    monkeypatch.setattr(
        energy_persistence,
        "SessionLocal",
        Session,
    )

    monkeypatch.setattr(
        energy_persistence,
        "get_verified_run_pod",
        lookup,
    )

    monkeypatch.setattr(
        energy_persistence,
        "get_pod_energy",
        telemetry,
    )

    yield SimpleNamespace(
        Session=Session,
        run_id=run_id,
        identity=identity,
        report=report,
        lookup=lookup,
        telemetry=telemetry,
    )

    engine.dispose()


def measurement_count(environment):

    with environment.Session() as db:

        return len(
            db.scalars(
                select(WorkloadEnergyMeasurement)
            ).all()
        )


# ==================================================
# 1. VALID PERSISTENCE AND IDEMPOTENCY
# ==================================================

def test_persists_verified_energy(environment):

    first = energy_persistence.collect_run_energy(
        environment.run_id
    )

    assert first["persisted"] is True

    assert first["reused_measurement"] is False

    assert first["observed_energy_joules"] == "40.064924"

    assert measurement_count(environment) == 1

    second = energy_persistence.collect_run_energy(
        environment.run_id
    )

    assert second["reused_measurement"] is True

    assert (
        first["measurement_id"]
        == second["measurement_id"]
    )

    assert measurement_count(environment) == 1

    environment.lookup.assert_called_once()

    environment.telemetry.assert_called_once_with(
        pod_uid=environment.identity.pod_uid,
        started_at=environment.identity.started_at,
        finished_at=environment.identity.finished_at,
    )


# ==================================================
# 2–6. INVALID ENERGY MEASUREMENTS
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("pod_uid", str(uuid4())),
        ("coverage_percent", 50.0),
        ("counter_resets", 1),
        ("extrapolated", True),
        ("observed_energy_joules", 1.0),
    ],
)
def test_rejects_invalid_measurement(
    environment,
    field,
    value,
):

    environment.report[field] = value

    with pytest.raises(
        energy_persistence.EnergyPersistenceError
    ):

        energy_persistence.collect_run_energy(
            environment.run_id
        )

    assert measurement_count(environment) == 0


# ==================================================
# 7. INELIGIBLE EXECUTION
# ==================================================

def test_rejects_running_execution(environment):

    with environment.Session() as db:

        run = db.get(
            WorkloadRun,
            environment.run_id,
        )

        run.status = "running"

        db.commit()

    with pytest.raises(
        energy_persistence.EnergyPersistenceError
    ):

        energy_persistence.collect_run_energy(
            environment.run_id
        )

    environment.lookup.assert_not_called()

    environment.telemetry.assert_not_called()

    assert measurement_count(environment) == 0


# ==================================================
# 8. TELEMETRY FAILURE
# ==================================================

def test_telemetry_failure_does_not_insert(environment):

    environment.telemetry.side_effect = RuntimeError(
        "Prometheus unavailable"
    )

    with pytest.raises(
        RuntimeError,
        match="Prometheus unavailable",
    ):

        energy_persistence.collect_run_energy(
            environment.run_id
        )

    assert measurement_count(environment) == 0


@pytest.mark.parametrize("profile", ["energy-benchmark-cpu250", "energy-benchmark-cpu1000"])
def test_f01_coverage_cannot_be_persisted(environment, profile):
    import json
    from pathlib import Path

    archive = Path(__file__).resolve().parents[1] / "evidence" / "F01"
    environment.report.update(json.loads((archive / "recovery-energy-recalculation.json").read_text()))
    with environment.Session() as db:
        db.get(WorkloadRun, environment.run_id).execution_profile = profile
        db.commit()

    with pytest.raises(energy_persistence.EnergyPersistenceError, match="95 percent"):
        energy_persistence.collect_run_energy(environment.run_id)
    assert measurement_count(environment) == 0
