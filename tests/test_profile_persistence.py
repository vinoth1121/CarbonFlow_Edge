
"""Tests for durable execution profile reservations."""

from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from backend.app.models.base import Base
from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.services.submission_intent import (
    reserve_smoke_intent,
    finalize_smoke_intent,
    SubmissionIntentConflict,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        yield session

    engine.dispose()


def create_workload(db, profile):
    benchmark = profile == "energy-benchmark"

    workload = Workload(
        id=str(uuid4()),
        name=(
            "CarbonFlow Energy Benchmark"
            if benchmark
            else "CarbonFlow Smoke Test"
        ),
        criticality="flexible",
        status="submitted",
        cpu_millicores=250 if benchmark else 100,
        memory_mib=64,
        allow_delay=False,
    )

    db.add(workload)
    db.commit()

    return workload.id


def get_run(db, workload_id):
    return db.scalars(
        select(WorkloadRun).where(
            WorkloadRun.workload_id == workload_id
        )
    ).one()


@pytest.mark.parametrize(
    "profile",
    ["smoke", "energy-benchmark"],
)
def test_profile_persisted(db, profile):

    workload_id = create_workload(db, profile)

    reserve_smoke_intent(
        db,
        workload_id,
        profile=profile,
    )

    run = get_run(db, workload_id)

    assert run.execution_profile == profile
    assert run.status == "unknown"
    assert run.kubernetes_uid is None


def test_benchmark_reservation_reused(db):

    workload_id = create_workload(
        db, "energy-benchmark"
    )

    first = reserve_smoke_intent(
        db,
        workload_id,
        profile="energy-benchmark",
    )

    second = reserve_smoke_intent(
        db,
        workload_id,
        profile="energy-benchmark",
    )

    assert first["reused_intent"] is False
    assert second["reused_intent"] is True

    assert first["job_name"] == second["job_name"]


def test_smoke_route_rejects_benchmark(db):

    workload_id = create_workload(
        db, "energy-benchmark"
    )

    with pytest.raises(SubmissionIntentConflict):
        reserve_smoke_intent(db, workload_id)


def test_benchmark_rejects_smoke_workload(db):

    workload_id = create_workload(db, "smoke")

    with pytest.raises(SubmissionIntentConflict):
        reserve_smoke_intent(
            db,
            workload_id,
            profile="energy-benchmark",
        )


def test_benchmark_finalization(db):

    workload_id = create_workload(
        db, "energy-benchmark"
    )

    reservation = reserve_smoke_intent(
        db,
        workload_id,
        profile="energy-benchmark",
    )

    uid = str(uuid4())

    result = finalize_smoke_intent(
        db,
        workload_id,
        {
            "job_name": reservation["job_name"],
            "namespace": reservation["namespace"],
            "kubernetes_uid": uid,
        },
        profile="energy-benchmark",
    )

    run = get_run(db, workload_id)

    assert result["status"] == "queued"
    assert run.execution_profile == "energy-benchmark"
    assert run.kubernetes_uid == uid


def test_wrong_profile_cannot_finalize(db):

    workload_id = create_workload(
        db, "energy-benchmark"
    )

    reservation = reserve_smoke_intent(
        db,
        workload_id,
        profile="energy-benchmark",
    )

    with pytest.raises(SubmissionIntentConflict):
        finalize_smoke_intent(
            db,
            workload_id,
            {
                "job_name": reservation["job_name"],
                "namespace": reservation["namespace"],
                "kubernetes_uid": str(uuid4()),
            },
            profile="smoke",
        )

    assert get_run(db, workload_id).status == "unknown"


def test_invalid_database_profile(db):

    workload_id = create_workload(db, "smoke")

    reserve_smoke_intent(db, workload_id)

    run = get_run(db, workload_id)

    run.execution_profile = "unsupported"

    with pytest.raises(IntegrityError):
        db.commit()

    db.rollback()
