
"""
CarbonFlow-Edge profile-aware execution integration tests.

Tests use mocked Kubernetes and database services.

No real Kubernetes Jobs are created.
No live MySQL records are modified.
"""

from types import SimpleNamespace
from unittest.mock import Mock, MagicMock
from uuid import UUID, uuid4

import pytest

from backend.app.services import kubernetes_jobs
from backend.app.services import submission_recovery
from backend.app.api.routes import workloads


# ==================================================
# TEST CONFIGURATION
# ==================================================

WORKLOAD_ID = str(uuid4())
JOB_UID = str(uuid4())

PROFILE = "energy-benchmark"
JOB_NAME = f"carbonflow-{WORKLOAD_ID}"
NAMESPACE = "carbonflow-jobs"


def job_result():

    return {
        "job_name": JOB_NAME,
        "namespace": NAMESPACE,
        "kubernetes_uid": JOB_UID,
        "submitted": True,
        "recovered_existing": False,
    }


# ==================================================
# KUBERNETES TEST ENVIRONMENT
# ==================================================

@pytest.fixture
def kubernetes_environment(monkeypatch):

    batch = Mock()

    response = SimpleNamespace(
        metadata=SimpleNamespace(
            name=JOB_NAME,
            namespace=NAMESPACE,
            uid=JOB_UID,
        )
    )

    batch.create_namespaced_job.return_value = response

    batch.read_namespaced_job.return_value = response

    verifier = Mock()

    monkeypatch.setattr(
        kubernetes_jobs,
        "get_kubernetes_client",
        lambda: batch,
    )

    monkeypatch.setattr(
        kubernetes_jobs,
        "verify_existing_smoke_job",
        verifier,
    )

    return batch, verifier


# ==================================================
# 1. BENCHMARK JOB SUBMISSION
# ==================================================

def test_submit_benchmark_profile(
    kubernetes_environment,
):

    batch, verifier = kubernetes_environment

    result = kubernetes_jobs.submit_smoke_job(
        WORKLOAD_ID,
        dry_run=False,
        profile=PROFILE,
    )

    body = (
        batch.create_namespaced_job
        .call_args.kwargs["body"]
    )

    assert body["metadata"]["labels"][
        "carbonflow-profile"
    ] == PROFILE

    assert result["kubernetes_uid"] == JOB_UID

    assert result["submitted"] is True

    verifier.assert_called_once()


# ==================================================
# 2. BENCHMARK JOB LOOKUP
# ==================================================

def test_read_benchmark_profile(
    kubernetes_environment,
):

    batch, verifier = kubernetes_environment

    result = kubernetes_jobs.read_existing_smoke_job(
        WORKLOAD_ID,
        profile=PROFILE,
    )

    expected_job = verifier.call_args.args[1]

    assert expected_job["metadata"]["labels"][
        "carbonflow-profile"
    ] == PROFILE

    assert result["recovered_existing"] is True

    batch.create_namespaced_job.assert_not_called()


# ==================================================
# 3. DURABLE BENCHMARK RECOVERY
# ==================================================

def test_recover_saved_benchmark_profile(
    monkeypatch,
):

    session = Mock()

    session.execute.return_value.first.return_value = (
        1,
        PROFILE,
    )

    context = MagicMock()

    context.__enter__.return_value = session

    context.__exit__.return_value = False

    monkeypatch.setattr(
        submission_recovery,
        "SessionLocal",
        lambda: context,
    )

    reader = Mock(
        return_value=job_result()
    )

    finalizer = Mock(
        return_value={
            "status": "queued",
            "kubernetes_uid": JOB_UID,
            "already_finalized": False,
        }
    )

    monkeypatch.setattr(
        submission_recovery,
        "read_existing_smoke_job",
        reader,
    )

    monkeypatch.setattr(
        submission_recovery,
        "finalize_smoke_intent",
        finalizer,
    )

    result = submission_recovery.recover_reserved_workload(
        WORKLOAD_ID
    )

    reader.assert_called_once_with(
        WORKLOAD_ID,
        attempt=1,
        profile=PROFILE,
    )

    finalizer.assert_called_once_with(
        session,
        WORKLOAD_ID,
        job_result(),
        attempt=1,
        profile=PROFILE,
    )

    assert result["recovered"] is True


# ==================================================
# 4 AND 5. BENCHMARK API SUBMISSION AND RECOVERY
# ==================================================

@pytest.mark.parametrize(
    "reused",
    [False, True],
)
def test_benchmark_endpoint_profile(
    monkeypatch,
    reused,
):

    db = Mock()

    reservation = Mock(
        return_value={
            "reused_intent": reused,
        }
    )

    submitter = Mock(
        return_value=job_result()
    )

    reader = Mock(
        return_value=job_result()
    )

    finalizer = Mock(
        return_value={
            "status": "queued",
            "already_finalized": False,
        }
    )

    monkeypatch.setattr(
        workloads,
        "reserve_smoke_intent",
        reservation,
    )

    monkeypatch.setattr(
        workloads,
        "submit_smoke_job",
        submitter,
    )

    monkeypatch.setattr(
        workloads,
        "read_existing_smoke_job",
        reader,
    )

    monkeypatch.setattr(
        workloads,
        "finalize_smoke_intent",
        finalizer,
    )

    result = workloads.run_energy_benchmark(
        UUID(WORKLOAD_ID),
        db,
    )

    reservation.assert_called_once_with(
        db,
        WORKLOAD_ID,
        profile=PROFILE,
    )

    if reused:

        reader.assert_called_once_with(
            WORKLOAD_ID,
            profile=PROFILE,
        )

        submitter.assert_not_called()

    else:

        submitter.assert_called_once_with(
            WORKLOAD_ID,
            dry_run=False,
            profile=PROFILE,
        )

        reader.assert_not_called()

    finalizer.assert_called_once_with(
        db,
        WORKLOAD_ID,
        job_result(),
        profile=PROFILE,
    )

    assert result["status"] == "queued"

    assert result["submitted"] is True

    assert result["reused_intent"] == reused
