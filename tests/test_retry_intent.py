
"""
CarbonFlow-Edge durable retry reservation tests.

Uses an isolated SQLite database.
No live Kubernetes or MySQL operations.
"""

from datetime import datetime, timezone, timedelta

import pytest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.app.models.base import Base
from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.services.kubernetes_jobs import (
    build_job_name,
)

from backend.app.services.retry_intent import (
    reserve_smoke_retry,
)

from backend.app.services.submission_intent import (
    SubmissionIntentConflict,
    finalize_smoke_intent,
)


WORKLOAD_ID = "50771ad6-db2b-4340-adcb-d5175336253b"


@pytest.fixture
def database(tmp_path):

    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'retry-test.sqlite'}"
    )

    Base.metadata.create_all(engine)

    factory = sessionmaker(
        bind=engine,
        expire_on_commit=False,
    )

    yield factory

    engine.dispose()


def seed_failed_workload(
    database,
    attempt=1,
    failure_age=60,
):

    now = datetime.now(
        timezone.utc
    ).replace(tzinfo=None)

    failed_at = now - timedelta(
        seconds=failure_age
    )

    with database() as db:

        db.add(
            Workload(
                id=WORKLOAD_ID,
                name="CarbonFlow Smoke Test",
                status="failed",
                criticality="flexible",
                cpu_millicores=100,
                memory_mib=64,
                allow_delay=False,
            )
        )

        db.flush()

        for number in range(1, attempt + 1):

            db.add(
                WorkloadRun(
                    workload_id=WORKLOAD_ID,
                    attempt=number,
                    namespace="carbonflow-jobs",
                    job_name=build_job_name(
                        WORKLOAD_ID,
                        number,
                    ),
                    kubernetes_uid=f"test-uid-{number}",
                    status="failed",
                    failure_reason="Simulated failure",
                    last_observed_at=failed_at,
                )
            )

        db.commit()


def test_reserve_second_attempt(database):

    seed_failed_workload(database)

    with database() as db:

        result = reserve_smoke_retry(
            db,
            WORKLOAD_ID,
        )

    assert result["attempt"] == 2
    assert result["reused_intent"] is False

    with database() as db:

        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        runs = db.scalars(
            select(WorkloadRun)
            .order_by(WorkloadRun.attempt)
        ).all()

        assert workload.status == "submitted"
        assert len(runs) == 2

        # Original failure must remain unchanged.
        assert runs[0].attempt == 1
        assert runs[0].status == "failed"
        assert runs[0].failure_reason == "Simulated failure"
        assert runs[0].kubernetes_uid == "test-uid-1"

        # New retry reservation.
        assert runs[1].attempt == 2
        assert runs[1].status == "unknown"
        assert runs[1].kubernetes_uid is None
        assert runs[1].job_name.endswith("-a2")


def test_reuses_retry_reservation(database):

    seed_failed_workload(database)

    with database() as db:

        reserve_smoke_retry(
            db,
            WORKLOAD_ID,
        )

    with database() as db:

        result = reserve_smoke_retry(
            db,
            WORKLOAD_ID,
        )

        assert result["attempt"] == 2
        assert result["reused_intent"] is True

        runs = db.scalars(
            select(WorkloadRun)
        ).all()

        assert len(runs) == 2


def test_maximum_attempt_limit(database):

    seed_failed_workload(
        database,
        attempt=3,
    )

    with database() as db:

        with pytest.raises(
            SubmissionIntentConflict,
            match="Maximum execution attempts",
        ):
            reserve_smoke_retry(
                db,
                WORKLOAD_ID,
            )


def test_retry_cooldown(database):

    seed_failed_workload(
        database,
        failure_age=0,
    )

    with database() as db:

        with pytest.raises(
            SubmissionIntentConflict,
            match="cooldown",
        ):
            reserve_smoke_retry(
                db,
                WORKLOAD_ID,
            )


def test_successful_workload_cannot_retry(database):

    seed_failed_workload(database)

    with database() as db:

        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        run = db.scalars(
            select(WorkloadRun)
        ).one()

        workload.status = "succeeded"
        run.status = "succeeded"

        db.commit()

        with pytest.raises(
            SubmissionIntentConflict,
            match="confirmed failed",
        ):
            reserve_smoke_retry(
                db,
                WORKLOAD_ID,
            )


def test_expired_deadline_prevents_retry(database):

    seed_failed_workload(database)

    with database() as db:

        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        workload.deadline_at = (
            datetime.now(timezone.utc)
            .replace(tzinfo=None)
            - timedelta(seconds=60)
        )

        db.commit()

        with pytest.raises(
            SubmissionIntentConflict,
            match="deadline has expired",
        ):
            reserve_smoke_retry(
                db,
                WORKLOAD_ID,
            )


def make_retry_job_result(attempt=2):

    return {
        "namespace": "carbonflow-jobs",
        "job_name": build_job_name(
            WORKLOAD_ID,
            attempt,
        ),
        "kubernetes_uid": f"retry-job-uid-{attempt}",
    }


def test_finalize_second_attempt(database):

    seed_failed_workload(database)

    with database() as db:
        reserve_smoke_retry(db, WORKLOAD_ID)

    with database() as db:

        result = finalize_smoke_intent(
            db,
            WORKLOAD_ID,
            make_retry_job_result(),
            attempt=2,
        )

        assert result["attempt"] == 2
        assert result["status"] == "queued"
        assert result["already_finalized"] is False

    with database() as db:

        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        runs = db.scalars(
            select(WorkloadRun)
            .order_by(WorkloadRun.attempt)
        ).all()

        assert workload.status == "queued"
        assert len(runs) == 2

        # Preserve first attempt.
        assert runs[0].status == "failed"
        assert runs[0].failure_reason == "Simulated failure"
        assert runs[0].kubernetes_uid == "test-uid-1"

        # Finalize only the second attempt.
        assert runs[1].attempt == 2
        assert runs[1].status == "queued"
        assert runs[1].kubernetes_uid == "retry-job-uid-2"


def test_repeated_retry_finalization(database):

    seed_failed_workload(database)

    with database() as db:
        reserve_smoke_retry(db, WORKLOAD_ID)

    job_result = make_retry_job_result()

    with database() as db:

        finalize_smoke_intent(
            db,
            WORKLOAD_ID,
            job_result,
            attempt=2,
        )

    with database() as db:

        result = finalize_smoke_intent(
            db,
            WORKLOAD_ID,
            job_result,
            attempt=2,
        )

        assert result["already_finalized"] is True
        assert result["status"] == "queued"

        runs = db.scalars(
            select(WorkloadRun)
        ).all()

        assert len(runs) == 2


def test_rejects_stale_attempt_finalization(database):

    seed_failed_workload(database)

    with database() as db:
        reserve_smoke_retry(db, WORKLOAD_ID)

    old_job = {
        "namespace": "carbonflow-jobs",
        "job_name": build_job_name(
            WORKLOAD_ID, 1
        ),
        "kubernetes_uid": "test-uid-1",
    }

    with database() as db:

        with pytest.raises(
            SubmissionIntentConflict,
            match="not the latest",
        ):
            finalize_smoke_intent(
                db,
                WORKLOAD_ID,
                old_job,
                attempt=1,
            )

    with database() as db:

        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        runs = db.scalars(
            select(WorkloadRun)
            .order_by(WorkloadRun.attempt)
        ).all()

        assert workload.status == "submitted"
        assert runs[0].status == "failed"
        assert runs[1].status == "unknown"


def test_retry_finalization_preserves_success(database):

    seed_failed_workload(database)

    with database() as db:
        reserve_smoke_retry(db, WORKLOAD_ID)

    job_result = make_retry_job_result()

    with database() as db:

        finalize_smoke_intent(
            db,
            WORKLOAD_ID,
            job_result,
            attempt=2,
        )

    # Simulate successful reconciliation.
    with database() as db:

        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        run = db.scalars(
            select(WorkloadRun)
            .where(WorkloadRun.attempt == 2)
        ).one()

        workload.status = "succeeded"
        run.status = "succeeded"

        db.commit()

    with database() as db:

        result = finalize_smoke_intent(
            db,
            WORKLOAD_ID,
            job_result,
            attempt=2,
        )

        assert result["already_finalized"] is True
        assert result["status"] == "succeeded"



from unittest.mock import MagicMock

from kubernetes.client.rest import ApiException

from backend.app.services import submission_recovery


@pytest.mark.parametrize("attempt", [2, 3])
def test_automatic_retry_recovery(
    database,
    monkeypatch,
    attempt,
):

    seed_failed_workload(
        database,
        attempt=attempt - 1,
    )

    # Reserve the next retry.
    with database() as db:

        intent = reserve_smoke_retry(
            db,
            WORKLOAD_ID,
        )

        assert intent["attempt"] == attempt

    # Use the temporary SQLite database.
    monkeypatch.setattr(
        submission_recovery,
        "SessionLocal",
        database,
    )

    job_result = make_retry_job_result(attempt)

    read_job = MagicMock(
        return_value=job_result
    )

    monkeypatch.setattr(
        submission_recovery,
        "read_existing_smoke_job",
        read_job,
    )

    # Run the automatic recovery scanner.
    submission_recovery.recover_pending_reservations()

    read_job.assert_called_once_with(
        WORKLOAD_ID,
        attempt=attempt,
    )

    # Verify persisted execution history.
    with database() as db:

        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        runs = db.scalars(
            select(WorkloadRun)
            .order_by(WorkloadRun.attempt)
        ).all()

        assert workload.status == "queued"
        assert len(runs) == attempt

        # Previous failures remain unchanged.
        for old_run in runs[:-1]:

            assert old_run.status == "failed"
            assert old_run.failure_reason == "Simulated failure"

        latest = runs[-1]

        assert latest.attempt == attempt
        assert latest.status == "queued"
        assert latest.kubernetes_uid == (
            job_result["kubernetes_uid"]
        )

    # A second scan must not recover the same Job again.
    submission_recovery.recover_pending_reservations()

    assert read_job.call_count == 1


def test_missing_retry_job_preserves_reservation(
    database,
    monkeypatch,
):

    seed_failed_workload(database)

    with database() as db:

        reserve_smoke_retry(
            db,
            WORKLOAD_ID,
        )

    monkeypatch.setattr(
        submission_recovery,
        "SessionLocal",
        database,
    )

    read_job = MagicMock(
        side_effect=ApiException(
            status=404,
            reason="Not Found",
        )
    )

    monkeypatch.setattr(
        submission_recovery,
        "read_existing_smoke_job",
        read_job,
    )

    result = (
        submission_recovery.recover_reserved_workload(
            WORKLOAD_ID
        )
    )

    assert result["recovered"] is False
    assert result["attempt"] == 2
    assert result["reason"] == "Kubernetes Job not found"

    read_job.assert_called_once_with(
        WORKLOAD_ID,
        attempt=2,
    )

    with database() as db:

        workload = db.get(
            Workload,
            WORKLOAD_ID,
        )

        runs = db.scalars(
            select(WorkloadRun)
            .order_by(WorkloadRun.attempt)
        ).all()

        assert workload.status == "submitted"
        assert len(runs) == 2

        assert runs[0].status == "failed"

        assert runs[1].status == "unknown"
        assert runs[1].kubernetes_uid is None
