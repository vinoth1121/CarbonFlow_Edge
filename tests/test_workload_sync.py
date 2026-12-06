
"""
CarbonFlow-Edge attempt-aware synchronization tests.

No real MySQL or Kubernetes operations.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.app.services.workload_sync import (
    sync_workload_status,
)


WORKLOAD_ID = "05608b7c-797a-4c71-a2b3-bc82cdb7e8d0"
NAMESPACE = "carbonflow-jobs"
JOB_UID = "test-kubernetes-uid"


def make_job_name(attempt):

    base = f"carbonflow-{WORKLOAD_ID}"

    if attempt == 1:
        return base

    return f"{base}-a{attempt}"


@pytest.fixture
def services():

    with (
        patch(
            "backend.app.services.workload_sync.SessionLocal"
        ) as session,
        patch(
            "backend.app.services.workload_sync.get_smoke_job_status"
        ) as kubernetes,
    ):

        db = session.return_value.__enter__.return_value

        workload = SimpleNamespace(
            status="running",
        )

        run = SimpleNamespace(
            attempt=1,
            namespace=NAMESPACE,
            job_name=make_job_name(1),
            kubernetes_uid=JOB_UID,
            status="running",
            started_at=None,
            finished_at=None,
            last_observed_at=None,
            failure_reason=None,
        )

        db.get.return_value = workload

        db.scalars.return_value.first.return_value = run

        kubernetes.return_value = {
            "status": "succeeded",
            "namespace": NAMESPACE,
            "job_name": make_job_name(1),
            "kubernetes_uid": JOB_UID,
            "started_at": None,
            "finished_at": None,
            "failure_reason": None,
        }

        yield db, workload, run, kubernetes


@pytest.mark.parametrize(
    "reason, expected",
    [
        (
            "BackoffLimitExceeded",
            "BackoffLimitExceeded",
        ),
        (
            None,
            "Kubernetes Job failed without a reported reason.",
        ),
        (
            "X" * 600,
            "X" * 500,
        ),
    ],
)
def test_failed_job_saves_failure_reason(
    services, reason, expected
):

    db, workload, run, kubernetes = services

    kubernetes.return_value["status"] = "failed"

    kubernetes.return_value["failure_reason"] = reason

    result = sync_workload_status(WORKLOAD_ID)

    assert workload.status == "failed"
    assert run.status == "failed"
    assert run.failure_reason == expected
    assert run.last_observed_at is not None

    assert result["updated"] is True

    db.commit.assert_called_once()


def test_missing_job_preserves_database_status(services):

    db, workload, run, kubernetes = services

    workload.status = "queued"
    run.status = "queued"

    kubernetes.return_value["status"] = "not_found"

    result = sync_workload_status(WORKLOAD_ID)

    assert workload.status == "queued"
    assert run.status == "queued"
    assert result["updated"] is False

    db.commit.assert_not_called()


def test_synchronizes_latest_second_attempt(services):

    db, workload, run, kubernetes = services

    run.attempt = 2
    run.job_name = make_job_name(2)

    kubernetes.return_value["job_name"] = (
        make_job_name(2)
    )

    result = sync_workload_status(WORKLOAD_ID)

    kubernetes.assert_called_once_with(
        WORKLOAD_ID,
        attempt=2,
    )

    assert result["attempt"] == 2
    assert workload.status == "succeeded"
    assert run.status == "succeeded"

    db.commit.assert_called_once()


def test_rejects_mismatched_kubernetes_uid(services):

    db, workload, run, kubernetes = services

    kubernetes.return_value["kubernetes_uid"] = (
        "different-kubernetes-uid"
    )

    with pytest.raises(
        RuntimeError,
        match="UID mismatch",
    ):
        sync_workload_status(WORKLOAD_ID)

    assert workload.status == "running"
    assert run.status == "running"

    db.commit.assert_not_called()


def test_missing_execution_record_prevents_sync(services):

    db, workload, run, kubernetes = services

    db.scalars.return_value.first.return_value = None

    with pytest.raises(
        RuntimeError,
        match="no execution record",
    ):
        sync_workload_status(WORKLOAD_ID)

    kubernetes.assert_not_called()
    db.commit.assert_not_called()


def test_prevents_backward_status_transition(services):

    db, workload, run, kubernetes = services

    kubernetes.return_value["status"] = "pending"

    result = sync_workload_status(WORKLOAD_ID)

    assert workload.status == "running"
    assert run.status == "running"
    assert result["updated"] is False

    db.commit.assert_called_once()


def test_preserves_completed_execution(services):

    db, workload, run, kubernetes = services

    workload.status = "succeeded"
    run.status = "succeeded"

    result = sync_workload_status(WORKLOAD_ID)

    assert result["updated"] is False
    assert workload.status == "succeeded"
    assert run.status == "succeeded"

    db.commit.assert_not_called()
