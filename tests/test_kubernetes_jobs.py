
"""
CarbonFlow-Edge Kubernetes Job status tests.

These tests mock the Kubernetes API.
They do not create real Jobs or modify MySQL.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from kubernetes.client.rest import ApiException

from backend.app.services.kubernetes_jobs import (
    NAMESPACE,
    get_smoke_job_status,
)


WORKLOAD_ID = "05608b7c-797a-4c71-a2b3-bc82cdb7e8d0"


def make_condition(kind, reason=None, message=None):
    return SimpleNamespace(
        type=kind,
        status="True",
        reason=reason,
        message=message,
    )


def make_job(
    *,
    active=0,
    succeeded=0,
    failed=0,
    conditions=None,
):
    return SimpleNamespace(
        metadata=SimpleNamespace(
            uid="test-kubernetes-uid",
            creation_timestamp=None,
        ),
        status=SimpleNamespace(
            active=active,
            succeeded=succeeded,
            failed=failed,
            conditions=conditions or [],
            start_time=None,
            completion_time=None,
        ),
    )


def check_status(job):
    fake_api = MagicMock()
    fake_api.read_namespaced_job.return_value = job

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=fake_api,
    ):
        result = get_smoke_job_status(WORKLOAD_ID)

    fake_api.read_namespaced_job.assert_called_once_with(
        name=f"carbonflow-{WORKLOAD_ID}",
        namespace=NAMESPACE,
        _request_timeout=15,
    )

    return result


@pytest.mark.parametrize(
    "job, expected_status",
    [
        (
            make_job(conditions=[make_condition("Complete")]),
            "succeeded",
        ),
        (
            make_job(conditions=[make_condition("Failed")]),
            "failed",
        ),
        (
            make_job(active=1),
            "running",
        ),
        (
            make_job(),
            "pending",
        ),
        (
            make_job(succeeded=1),
            "pending",
        ),
        (
            make_job(failed=1),
            "pending",
        ),
    ],
)
def test_kubernetes_job_states(job, expected_status):
    result = check_status(job)
    assert result["status"] == expected_status


def test_failure_reason():
    job = make_job(
        failed=1,
        conditions=[
            make_condition(
                "Failed",
                reason="BackoffLimitExceeded",
                message="Job reached its retry limit",
            )
        ],
    )

    result = check_status(job)

    assert result["status"] == "failed"
    assert "BackoffLimitExceeded" in result["failure_reason"]
    assert len(result["failure_reason"]) <= 500


def test_missing_job():
    fake_api = MagicMock()
    fake_api.read_namespaced_job.side_effect = ApiException(
        status=404,
        reason="Not Found",
    )

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=fake_api,
    ):
        result = get_smoke_job_status(WORKLOAD_ID)

    assert result["status"] == "not_found"
    assert result["failure_reason"] is None


def test_non_404_api_errors_propagate():
    fake_api = MagicMock()
    fake_api.read_namespaced_job.side_effect = ApiException(
        status=403,
        reason="Forbidden",
    )

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=fake_api,
    ):
        with pytest.raises(ApiException) as error:
            get_smoke_job_status(WORKLOAD_ID)

    assert error.value.status == 403
