
"""
Tests for durable execution reservations.

No real database or Kubernetes operations.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.services.submission_intent import (
    SubmissionIntentConflict,
    reserve_smoke_intent,
    finalize_smoke_intent,
)


WORKLOAD_ID = "05608b7c-797a-4c71-a2b3-bc82cdb7e8d0"
JOB_NAME = f"carbonflow-{WORKLOAD_ID}"


def make_workload(status="submitted"):
    return SimpleNamespace(
        status=status,
        name="CarbonFlow Smoke Test",
        criticality="flexible",
        cpu_millicores=100,
        memory_mib=64,
        allow_delay=False,
    )


def test_creates_first_execution_reservation():
    db = MagicMock()
    db.get.return_value = make_workload()
    db.scalars.return_value.first.return_value = None

    result = reserve_smoke_intent(db, WORKLOAD_ID)

    run = db.add.call_args.args[0]

    assert run.attempt == 1
    assert run.status == "unknown"
    assert run.job_name == JOB_NAME
    assert run.kubernetes_uid is None

    assert result["reused_intent"] is False
    assert result["job_name"] == JOB_NAME

    db.commit.assert_called_once()


def test_reuses_existing_unknown_reservation():
    db = MagicMock()
    db.get.return_value = make_workload()

    existing = SimpleNamespace(
    status="unknown",
    namespace="carbonflow-jobs",
    job_name=JOB_NAME,
    kubernetes_uid=None,
    execution_profile="smoke",
)

    db.scalars.return_value.first.return_value = existing

    result = reserve_smoke_intent(db, WORKLOAD_ID)

    assert result["reused_intent"] is True
    db.add.assert_not_called()
    db.commit.assert_called_once()


def test_rejects_already_completed_workload():
    db = MagicMock()
    db.get.return_value = make_workload("succeeded")

    with pytest.raises(SubmissionIntentConflict):
        reserve_smoke_intent(db, WORKLOAD_ID)

    db.add.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_called_once()


def test_rejects_conflicting_reservation():
    db = MagicMock()
    db.get.return_value = make_workload()

    existing = SimpleNamespace(
        status="running",
        namespace="carbonflow-jobs",
        job_name=JOB_NAME,
        kubernetes_uid="existing-uid",
    )

    db.scalars.return_value.first.return_value = existing

    with pytest.raises(SubmissionIntentConflict):
        reserve_smoke_intent(db, WORKLOAD_ID)

    db.commit.assert_not_called()
    db.rollback.assert_called_once()


def make_job_result():
    return {
        "namespace": "carbonflow-jobs",
        "job_name": JOB_NAME,
        "kubernetes_uid": "verified-job-uid",
    }


def make_finalize_db(
    execution_profile="smoke",
    workload_status="submitted",
    run_status="unknown",
    run_uid=None,
):
    db = MagicMock()
    workload = make_workload(workload_status)

    run = SimpleNamespace(
        execution_profile="smoke",
        attempt=1,
        namespace="carbonflow-jobs",
        job_name=JOB_NAME,
        kubernetes_uid=run_uid,
        status=run_status,
    )

    db.get.return_value = workload
    db.scalars.return_value.first.return_value = run

    return db, workload, run


def test_finalize_reserved_execution():
    db, workload, run = make_finalize_db()

    result = finalize_smoke_intent(
        db, WORKLOAD_ID, make_job_result()
    )

    assert workload.status == "queued"
    assert run.status == "queued"
    assert run.kubernetes_uid == "verified-job-uid"
    assert result["already_finalized"] is False
    db.commit.assert_called_once()


def test_finalization_preserves_running_execution():
    db, workload, run = make_finalize_db(
        workload_status="running",
        run_status="running",
        run_uid="verified-job-uid",
    )

    result = finalize_smoke_intent(
        db, WORKLOAD_ID, make_job_result()
    )

    assert result["status"] == "running"
    assert result["already_finalized"] is True
    assert workload.status == "running"
    assert run.status == "running"

    db.commit.assert_not_called()
    db.rollback.assert_called_once()


def test_finalization_rejects_conflicting_uid():
    db, _, _ = make_finalize_db(
        run_uid="different-job-uid"
    )

    with pytest.raises(SubmissionIntentConflict):
        finalize_smoke_intent(
            db, WORKLOAD_ID, make_job_result()
        )

    db.commit.assert_not_called()
    db.rollback.assert_called_once()


def test_finalization_rejects_missing_reservation():
    db, _, _ = make_finalize_db()
    db.scalars.return_value.first.return_value = None

    with pytest.raises(SubmissionIntentConflict):
        finalize_smoke_intent(
            db, WORKLOAD_ID, make_job_result()
        )

    db.commit.assert_not_called()
    db.rollback.assert_called_once()


def test_finalization_rejects_wrong_job_name():
    db, _, _ = make_finalize_db()

    job_result = make_job_result()
    job_result["job_name"] = "unexpected-job"

    with pytest.raises(SubmissionIntentConflict):
        finalize_smoke_intent(
            db, WORKLOAD_ID, job_result
        )

    db.commit.assert_not_called()
