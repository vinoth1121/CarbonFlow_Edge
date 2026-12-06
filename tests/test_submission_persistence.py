
"""
Test durable execution reservations with a real
temporary SQLite database.

No production MySQL or Kubernetes connections.
"""

import pytest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.app.models.base import Base
from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.services.submission_intent import (
    reserve_smoke_intent,
    finalize_smoke_intent,
)


WORKLOAD_ID = "05608b7c-797a-4c71-a2b3-bc82cdb7e8d0"
JOB_NAME = f"carbonflow-{WORKLOAD_ID}"
JOB_UID = "test-persistent-job-uid"


@pytest.fixture
def database(tmp_path):
    database_path = tmp_path / "carbonflow-test.sqlite"

    engine = create_engine(
        f"sqlite+pysqlite:///{database_path}"
    )

    Base.metadata.create_all(engine)

    session_factory = sessionmaker(
        bind=engine,
        expire_on_commit=False,
    )

    # Create a test workload in the temporary database.
    with session_factory() as db:
        db.add(
            Workload(
                id=WORKLOAD_ID,
                name="CarbonFlow Smoke Test",
                criticality="flexible",
                status="submitted",
                cpu_millicores=100,
                memory_mib=64,
                allow_delay=False,
            )
        )
        db.commit()

    yield session_factory

    engine.dispose()


def test_reservation_and_finalization_persist(database):

    # First request creates a durable reservation.
    with database() as db:
        first = reserve_smoke_intent(
            db, WORKLOAD_ID
        )

    assert first["reused_intent"] is False

    # A separate database session can see the reservation.
    with database() as db:
        run = db.scalars(
            select(WorkloadRun)
        ).one()

        assert run.attempt == 1
        assert run.status == "unknown"
        assert run.kubernetes_uid is None

    # A second request must reuse the same reservation.
    with database() as db:
        second = reserve_smoke_intent(
            db, WORKLOAD_ID
        )

    assert second["reused_intent"] is True

    job_result = {
        "namespace": "carbonflow-jobs",
        "job_name": JOB_NAME,
        "kubernetes_uid": JOB_UID,
    }

    # Finalize the reservation.
    with database() as db:
        finalized = finalize_smoke_intent(
            db,
            WORKLOAD_ID,
            job_result,
        )

    assert finalized["status"] == "queued"
    assert finalized["already_finalized"] is False

    # Repeating finalization must be harmless.
    with database() as db:
        repeated = finalize_smoke_intent(
            db,
            WORKLOAD_ID,
            job_result,
        )

    assert repeated["already_finalized"] is True

    # Confirm persisted status in a fresh session.
    with database() as db:
        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        runs = db.scalars(
            select(WorkloadRun)
        ).all()

        assert workload.status == "queued"
        assert len(runs) == 1
        assert runs[0].status == "queued"
        assert runs[0].kubernetes_uid == JOB_UID
        assert runs[0].attempt == 1
