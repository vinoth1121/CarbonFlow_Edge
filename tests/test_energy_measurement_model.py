
"""Database constraint tests for energy measurements."""

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models.base import Base
from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun
from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)


WORKLOAD_ID = str(uuid4())
RUN_ID = str(uuid4())
POD_UID = str(uuid4())


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)

    with Session(engine) as session:

        workload = Workload(
            id=WORKLOAD_ID,
            name="Energy Model Test",
            criticality="flexible",
            status="succeeded",
            cpu_millicores=250,
            memory_mib=64,
            allow_delay=False,
        )

        session.add(workload)
        session.flush()

        run = WorkloadRun(
            id=RUN_ID,
            workload_id=WORKLOAD_ID,
            attempt=1,
            namespace="carbonflow-jobs",
            job_name=f"carbonflow-{WORKLOAD_ID}",
            kubernetes_uid=str(uuid4()),
            status="succeeded",
        )

        session.add(run)
        session.commit()

        yield session

    engine.dispose()


def build_measurement(**overrides):

    fields = {
        "workload_run_id": RUN_ID,
        "pod_uid": POD_UID,
        "pod_name": "test-energy-pod",
        "namespace": "carbonflow-jobs",
        "node_name": "test-node",
        "observed_energy_joules": Decimal("27.321061"),
        "observed_average_power_watts": Decimal("0.260201"),
        "first_counter_joules": Decimal("1.007178"),
        "last_counter_joules": Decimal("28.328239"),
        "execution_duration_seconds": Decimal("120.000"),
        "observed_duration_seconds": Decimal("105.000"),
        "sample_count": 8,
        "coverage_percent": Decimal("87.50"),
        "largest_sample_gap_seconds": Decimal("15.000"),
        "unobserved_start_seconds": Decimal("4.119"),
        "unobserved_end_seconds": Decimal("10.881"),
        "extrapolated": False,
        "started_at": datetime(2026, 11, 24, 12, 52, 46),
        "finished_at": datetime(2026, 11, 24, 12, 54, 46),
    }

    fields.update(overrides)

    return WorkloadEnergyMeasurement(**fields)


def test_energy_measurement_roundtrip(db):
    measurement = build_measurement()

    db.add(measurement)
    db.commit()

    saved = db.get(
        WorkloadEnergyMeasurement,
        measurement.id,
    )

    assert saved.pod_uid == POD_UID
    assert saved.sample_count == 8

    assert saved.observed_energy_joules == (
        Decimal("27.321061")
    )

    assert saved.coverage_percent == Decimal("87.50")
    assert saved.extrapolated is False


def test_duplicate_pod_uid_rejected(db):
    db.add(build_measurement())
    db.commit()

    db.add(build_measurement())

    with pytest.raises(IntegrityError):
        db.commit()

    db.rollback()


def test_multiple_pods_per_execution(db):
    db.add(build_measurement())

    db.add(
        build_measurement(
            pod_uid=str(uuid4()),
            pod_name="second-test-pod",
        )
    )

    db.commit()

    assert db.query(
        WorkloadEnergyMeasurement
    ).count() == 2


def test_missing_execution_rejected(db):
    db.add(
        build_measurement(
            workload_run_id=str(uuid4()),
        )
    )

    with pytest.raises(IntegrityError):
        db.commit()

    db.rollback()


@pytest.mark.parametrize(
    "overrides",
    [
        {"observed_energy_joules": Decimal("-1")},
        {"coverage_percent": Decimal("101")},
        {"sample_count": 1},
        {"observed_duration_seconds": Decimal("121")},
        {"last_counter_joules": Decimal("0")},
        {"largest_sample_gap_seconds": Decimal("0")},
    ],
)
def test_invalid_measurements_rejected(db, overrides):
    db.add(build_measurement(**overrides))

    with pytest.raises(IntegrityError):
        db.commit()

    db.rollback()


def test_execution_deletion_restricted(db):
    db.add(build_measurement())
    db.commit()

    run = db.get(WorkloadRun, RUN_ID)
    db.delete(run)

    with pytest.raises(IntegrityError):
        db.commit()

    db.rollback()
