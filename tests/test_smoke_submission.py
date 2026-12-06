
"""
Unit tests for durable smoke-test API submission.

All external operations are mocked.
"""

from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from fastapi import HTTPException
from kubernetes.client.rest import ApiException
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.routes.workloads import run_smoke_workload
from backend.app.services.submission_intent import (
    SubmissionIntentConflict,
)

WORKLOAD_ID = "05608b7c-797a-4c71-a2b3-bc82cdb7e8d0"
JOB_NAME = f"carbonflow-{WORKLOAD_ID}"


def job_result():
    return {
        "namespace": "carbonflow-jobs",
        "job_name": JOB_NAME,
        "kubernetes_uid": "verified-test-uid",
        "recovered_existing": False,
    }


@pytest.fixture
def services():
    with (
        patch(
            "backend.app.api.routes.workloads.reserve_smoke_intent"
        ) as reserve,
        patch(
            "backend.app.api.routes.workloads.submit_smoke_job"
        ) as submit,
        patch(
            "backend.app.api.routes.workloads.read_existing_smoke_job"
        ) as read,
        patch(
            "backend.app.api.routes.workloads.finalize_smoke_intent"
        ) as finalize,
    ):
        reserve.return_value = {
            "workload_id": WORKLOAD_ID,
            "reused_intent": False,
        }

        submit.return_value = job_result()
        read.return_value = {
            **job_result(),
            "recovered_existing": True,
        }

        finalize.return_value = {
            "status": "queued",
            "already_finalized": False,
        }

        yield reserve, submit, read, finalize


def execute(db):
    return run_smoke_workload(UUID(WORKLOAD_ID), db=db)


def test_new_reservation_submits_and_finalizes(services):
    reserve, submit, read, finalize = services
    db = MagicMock()

    result = execute(db)

    reserve.assert_called_once_with(db, WORKLOAD_ID)
    submit.assert_called_once_with(
        WORKLOAD_ID, dry_run=False
    )
    read.assert_not_called()
    finalize.assert_called_once_with(
        db, WORKLOAD_ID, submit.return_value
    )

    assert result["status"] == "queued"
    assert result["reused_intent"] is False


def test_existing_reservation_only_reads_job(services):
    reserve, submit, read, finalize = services
    reserve.return_value["reused_intent"] = True
    db = MagicMock()

    result = execute(db)

    submit.assert_not_called()
    read.assert_called_once_with(WORKLOAD_ID)
    finalize.assert_called_once_with(
        db, WORKLOAD_ID, read.return_value
    )
    assert result["recovered_existing"] is True


def test_missing_recovery_job_is_not_recreated(services):
    reserve, submit, read, finalize = services
    reserve.return_value["reused_intent"] = True
    read.side_effect = ApiException(
        status=404, reason="Not Found"
    )

    with pytest.raises(HTTPException) as error:
        execute(MagicMock())

    assert error.value.status_code == 409
    submit.assert_not_called()
    finalize.assert_not_called()


def test_reservation_conflict_stops_submission(services):
    reserve, submit, read, finalize = services
    reserve.side_effect = SubmissionIntentConflict(
        "Already reserved"
    )

    with pytest.raises(HTTPException) as error:
        execute(MagicMock())

    assert error.value.status_code == 409
    submit.assert_not_called()
    read.assert_not_called()
    finalize.assert_not_called()


def test_missing_workload_returns_404(services):
    reserve, submit, read, finalize = services
    reserve.side_effect = LookupError("Not found")

    with pytest.raises(HTTPException) as error:
        execute(MagicMock())

    assert error.value.status_code == 404
    submit.assert_not_called()
    read.assert_not_called()
    finalize.assert_not_called()


def test_kubernetes_failure_does_not_finalize(services):
    reserve, submit, read, finalize = services
    submit.side_effect = ApiException(
        status=503, reason="Unavailable"
    )

    with pytest.raises(HTTPException) as error:
        execute(MagicMock())

    assert error.value.status_code == 502
    reserve.assert_called_once()
    finalize.assert_not_called()


def test_database_finalization_failure(services):
    reserve, submit, read, finalize = services
    finalize.side_effect = SQLAlchemyError(
        "Simulated database error"
    )

    with pytest.raises(HTTPException) as error:
        execute(MagicMock())

    assert error.value.status_code == 500
    submit.assert_called_once()
    finalize.assert_called_once()


def test_mismatched_existing_job_is_rejected(services):
    reserve, submit, read, finalize = services
    reserve.return_value["reused_intent"] = True
    read.side_effect = ValueError(
        "Job identity mismatch"
    )

    with pytest.raises(HTTPException) as error:
        execute(MagicMock())

    assert error.value.status_code == 409
    submit.assert_not_called()
    finalize.assert_not_called()
