
"""
CarbonFlow-Edge retry endpoint unit tests.

All database and Kubernetes service operations
are mocked. Live infrastructure is not modified.
"""

from unittest.mock import MagicMock

import pytest

from fastapi import HTTPException
from kubernetes.client.rest import ApiException

from backend.app.api.routes import workloads as routes

from backend.app.services.submission_intent import (
    SubmissionIntentConflict,
)


WORKLOAD_ID = "50771ad6-db2b-4340-adcb-d5175336253b"

JOB_NAME = f"carbonflow-{WORKLOAD_ID}-a2"

JOB_UID = "retry-test-uid-2"

NAMESPACE = "carbonflow-jobs"


@pytest.fixture
def services(monkeypatch):

    db = MagicMock()

    reserve = MagicMock(
        return_value={
            "workload_id": WORKLOAD_ID,
            "attempt": 2,
            "job_name": JOB_NAME,
            "namespace": NAMESPACE,
            "reused_intent": False,
        }
    )

    submit = MagicMock(
        return_value={
            "job_name": JOB_NAME,
            "namespace": NAMESPACE,
            "kubernetes_uid": JOB_UID,
            "submitted": True,
            "recovered_existing": False,
        }
    )

    read = MagicMock(
        return_value={
            "job_name": JOB_NAME,
            "namespace": NAMESPACE,
            "kubernetes_uid": JOB_UID,
            "recovered_existing": True,
        }
    )

    finalize = MagicMock(
        return_value={
            "workload_id": WORKLOAD_ID,
            "attempt": 2,
            "job_name": JOB_NAME,
            "kubernetes_uid": JOB_UID,
            "status": "queued",
            "already_finalized": False,
        }
    )

    monkeypatch.setattr(
        routes,
        "reserve_smoke_retry",
        reserve,
    )

    monkeypatch.setattr(
        routes,
        "submit_smoke_job",
        submit,
    )

    monkeypatch.setattr(
        routes,
        "read_existing_smoke_job",
        read,
    )

    monkeypatch.setattr(
        routes,
        "finalize_smoke_intent",
        finalize,
    )

    return db, reserve, submit, read, finalize


def test_retry_creates_second_attempt(services):

    db, reserve, submit, read, finalize = services

    result = routes.retry_workload(
        WORKLOAD_ID,
        db=db,
    )

    reserve.assert_called_once_with(
        db,
        WORKLOAD_ID,
    )

    submit.assert_called_once_with(
        WORKLOAD_ID,
        attempt=2,
        dry_run=False,
    )

    read.assert_not_called()

    finalize.assert_called_once_with(
        db,
        WORKLOAD_ID,
        submit.return_value,
        attempt=2,
    )

    assert result["attempt"] == 2
    assert result["status"] == "queued"
    assert result["job_name"] == JOB_NAME
    assert result["kubernetes_uid"] == JOB_UID
    assert result["reused_intent"] is False


def test_retry_recovers_existing_job(services):

    db, reserve, submit, read, finalize = services

    reserve.return_value["reused_intent"] = True

    result = routes.retry_workload(
        WORKLOAD_ID,
        db=db,
    )

    submit.assert_not_called()

    read.assert_called_once_with(
        WORKLOAD_ID,
        attempt=2,
    )

    finalize.assert_called_once_with(
        db,
        WORKLOAD_ID,
        read.return_value,
        attempt=2,
    )

    assert result["reused_intent"] is True
    assert result["recovered_existing"] is True


def test_missing_retry_job_is_not_recreated(services):

    db, reserve, submit, read, finalize = services

    reserve.return_value["reused_intent"] = True

    read.side_effect = ApiException(status=404)

    with pytest.raises(HTTPException) as error:

        routes.retry_workload(
            WORKLOAD_ID,
            db=db,
        )

    assert error.value.status_code == 409

    read.assert_called_once()
    submit.assert_not_called()
    finalize.assert_not_called()


def test_retry_cooldown_conflict(services):

    db, reserve, submit, read, finalize = services

    reserve.side_effect = SubmissionIntentConflict(
        "Retry cooldown has not elapsed."
    )

    with pytest.raises(HTTPException) as error:

        routes.retry_workload(
            WORKLOAD_ID,
            db=db,
        )

    assert error.value.status_code == 409
    assert "cooldown" in error.value.detail

    submit.assert_not_called()
    read.assert_not_called()
    finalize.assert_not_called()


def test_kubernetes_submission_failure(services):

    db, reserve, submit, read, finalize = services

    submit.side_effect = ApiException(status=503)

    with pytest.raises(HTTPException) as error:

        routes.retry_workload(
            WORKLOAD_ID,
            db=db,
        )

    assert error.value.status_code == 502

    reserve.assert_called_once()
    submit.assert_called_once()
    finalize.assert_not_called()


def test_retry_finalization_conflict(services):

    db, reserve, submit, read, finalize = services

    finalize.side_effect = SubmissionIntentConflict(
        "Execution reservation identity mismatch."
    )

    with pytest.raises(HTTPException) as error:

        routes.retry_workload(
            WORKLOAD_ID,
            db=db,
        )

    assert error.value.status_code == 409

    submit.assert_called_once()
    finalize.assert_called_once()


def test_retry_unknown_workload(services):

    db, reserve, submit, read, finalize = services

    reserve.side_effect = LookupError(
        "Workload not found."
    )

    with pytest.raises(HTTPException) as error:

        routes.retry_workload(
            WORKLOAD_ID,
            db=db,
        )

    assert error.value.status_code == 404

    submit.assert_not_called()
    read.assert_not_called()
    finalize.assert_not_called()


def test_retry_invalid_workload_id(services):

    db, reserve, submit, read, finalize = services

    with pytest.raises(HTTPException) as error:

        routes.retry_workload(
            "invalid-id",
            db=db,
        )

    assert error.value.status_code == 422

    reserve.assert_not_called()
    submit.assert_not_called()
    read.assert_not_called()
    finalize.assert_not_called()
