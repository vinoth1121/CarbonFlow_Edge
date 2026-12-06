
"""
CarbonFlow-Edge automatic submission recovery tests.

Validates:
- Smoke-test execution recovery.
- Energy benchmark recovery.
- Retry attempt recovery.
- Missing Kubernetes Job handling.
- Kubernetes API error propagation.
- Job identity mismatch protection.
- Missing reservation handling.
- Database finalization conflict handling.

All external services are mocked.
No live MySQL or Kubernetes data is modified.
"""

from uuid import uuid4
from unittest.mock import MagicMock, patch

import pytest

from kubernetes.client.rest import ApiException

from backend.app.services.submission_recovery import (
    recover_reserved_workload,
)

from backend.app.services.submission_intent import (
    SubmissionIntentConflict,
)


# ==================================================
# TEST CONFIGURATION
# ==================================================

WORKLOAD_ID = str(uuid4())
JOB_UID = str(uuid4())

JOB_NAME = f"carbonflow-{WORKLOAD_ID}"
NAMESPACE = "carbonflow-jobs"

SMOKE_PROFILE = "smoke"
BENCHMARK_PROFILE = "energy-benchmark"


def make_job_result(attempt=1):

    job_name = JOB_NAME

    if attempt > 1:
        job_name = f"{JOB_NAME}-a{attempt}"

    return {
        "job_name": job_name,
        "namespace": NAMESPACE,
        "kubernetes_uid": JOB_UID,
        "dry_run": False,
        "submitted": True,
        "recovered_existing": True,
    }


# ==================================================
# MOCK SERVICE FIXTURE
# ==================================================

@pytest.fixture
def services():

    with (
        patch(
            "backend.app.services.submission_recovery.SessionLocal"
        ) as session_local,

        patch(
            "backend.app.services.submission_recovery.read_existing_smoke_job"
        ) as read,

        patch(
            "backend.app.services.submission_recovery.finalize_smoke_intent"
        ) as finalize,
    ):

        db = MagicMock()

        session_local.return_value.__enter__.return_value = db

        session_local.return_value.__exit__.return_value = False

        # The recovery query now returns TWO columns:
        # execution attempt and execution profile.

        db.execute.return_value.first.return_value = (
            1,
            SMOKE_PROFILE,
        )

        read.return_value = make_job_result()

        finalize.return_value = {
            "workload_id": WORKLOAD_ID,
            "attempt": 1,
            "job_name": JOB_NAME,
            "kubernetes_uid": JOB_UID,
            "status": "queued",
            "already_finalized": False,
        }

        yield db, read, finalize


# ==================================================
# 1. RECOVER AN UNFINISHED SMOKE RESERVATION
# ==================================================

def test_recovers_unfinished_reservation(services):

    db, read, finalize = services

    result = recover_reserved_workload(
        WORKLOAD_ID
    )

    db.execute.assert_called_once()

    read.assert_called_once_with(
        WORKLOAD_ID,
        attempt=1,
    )

    finalize.assert_called_once_with(
        db,
        WORKLOAD_ID,
        make_job_result(),
        attempt=1,
    )

    assert result["workload_id"] == WORKLOAD_ID
    assert result["attempt"] == 1
    assert result["recovered"] is True
    assert result["status"] == "queued"
    assert result["kubernetes_uid"] == JOB_UID
    assert result["already_finalized"] is False


# ==================================================
# 2. MISSING JOB MUST NOT FINALIZE RESERVATION
# ==================================================

def test_missing_job_does_not_finalize(services):

    db, read, finalize = services

    read.side_effect = ApiException(
        status=404,
        reason="Not Found",
    )

    result = recover_reserved_workload(
        WORKLOAD_ID
    )

    assert result["recovered"] is False

    assert result["reason"] == (
        "Kubernetes Job not found"
    )

    assert result["attempt"] == 1

    finalize.assert_not_called()


# ==================================================
# 3. KUBERNETES API ERROR PROPAGATION
# ==================================================

def test_kubernetes_api_error_propagates(services):

    db, read, finalize = services

    read.side_effect = ApiException(
        status=503,
        reason="Service Unavailable",
    )

    with pytest.raises(ApiException) as error:

        recover_reserved_workload(
            WORKLOAD_ID
        )

    assert error.value.status == 503

    finalize.assert_not_called()


# ==================================================
# 4. REJECT INCORRECT KUBERNETES JOB IDENTITY
# ==================================================

def test_job_identity_mismatch_does_not_finalize(
    services,
):

    db, read, finalize = services

    read.side_effect = ValueError(
        "Kubernetes Job identity mismatch."
    )

    with pytest.raises(
        ValueError,
        match="identity mismatch",
    ):

        recover_reserved_workload(
            WORKLOAD_ID
        )

    finalize.assert_not_called()


# ==================================================
# 5. NO UNFINISHED RESERVATION
# ==================================================

def test_no_unfinished_reservation_skips_recovery(
    services,
):

    db, read, finalize = services

    db.execute.return_value.first.return_value = None

    result = recover_reserved_workload(
        WORKLOAD_ID
    )

    assert result["workload_id"] == WORKLOAD_ID

    assert result["recovered"] is False

    assert result["reason"] == (
        "No unfinished reservation"
    )

    read.assert_not_called()

    finalize.assert_not_called()


# ==================================================
# 6. RECOVER A SMOKE RETRY ATTEMPT
# ==================================================

def test_recovers_retry_attempt(services):

    db, read, finalize = services

    db.execute.return_value.first.return_value = (
        2,
        SMOKE_PROFILE,
    )

    read.return_value = make_job_result(
        attempt=2
    )

    finalize.return_value = {
        "workload_id": WORKLOAD_ID,
        "attempt": 2,
        "job_name": f"{JOB_NAME}-a2",
        "kubernetes_uid": JOB_UID,
        "status": "queued",
        "already_finalized": False,
    }

    result = recover_reserved_workload(
        WORKLOAD_ID
    )

    read.assert_called_once_with(
        WORKLOAD_ID,
        attempt=2,
    )

    finalize.assert_called_once_with(
        db,
        WORKLOAD_ID,
        make_job_result(attempt=2),
        attempt=2,
    )

    assert result["recovered"] is True

    assert result["attempt"] == 2

    assert result["status"] == "queued"


# ==================================================
# 7. RECOVER AN ENERGY BENCHMARK RESERVATION
# ==================================================

def test_recovers_energy_benchmark_profile(services):

    db, read, finalize = services

    db.execute.return_value.first.return_value = (
        1,
        BENCHMARK_PROFILE,
    )

    result = recover_reserved_workload(
        WORKLOAD_ID
    )

    read.assert_called_once_with(
        WORKLOAD_ID,
        attempt=1,
        profile=BENCHMARK_PROFILE,
    )

    finalize.assert_called_once_with(
        db,
        WORKLOAD_ID,
        make_job_result(),
        attempt=1,
        profile=BENCHMARK_PROFILE,
    )

    assert result["recovered"] is True

    assert result["attempt"] == 1

    assert result["status"] == "queued"

    assert result["kubernetes_uid"] == JOB_UID


# ==================================================
# 8. DATABASE FINALIZATION CONFLICT
# ==================================================

def test_finalization_conflict_propagates(services):

    db, read, finalize = services

    finalize.side_effect = SubmissionIntentConflict(
        "Execution reservation identity mismatch."
    )

    with pytest.raises(
        SubmissionIntentConflict,
        match="identity mismatch",
    ):

        recover_reserved_workload(
            WORKLOAD_ID
        )

    read.assert_called_once()

    finalize.assert_called_once()
