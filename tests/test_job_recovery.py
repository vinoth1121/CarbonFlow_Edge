
"""
CarbonFlow-Edge Kubernetes Job recovery tests.

No real Kubernetes Jobs or MySQL records are changed.
"""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from kubernetes.client.rest import ApiException

from backend.app.services.kubernetes_jobs import (
    NAMESPACE,
    build_smoke_job,
    submit_smoke_job,
    read_existing_smoke_job,
)


WORKLOAD_ID = "05608b7c-797a-4c71-a2b3-bc82cdb7e8d0"
JOB_NAME = f"carbonflow-{WORKLOAD_ID}"


def fake_job_response():
    return SimpleNamespace(
        metadata=SimpleNamespace(
            name=JOB_NAME,
            namespace=NAMESPACE,
            uid="mock-kubernetes-uid",
        )
    )


def observed_job():
    job = deepcopy(build_smoke_job(WORKLOAD_ID))
    job["metadata"]["uid"] = "mock-kubernetes-uid"
    return job


def test_new_job_submission():
    api = MagicMock()
    api.create_namespaced_job.return_value = fake_job_response()

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=api,
    ):
        result = submit_smoke_job(WORKLOAD_ID, dry_run=False)

    assert result["submitted"] is True
    assert result["recovered_existing"] is False
    assert result["job_name"] == JOB_NAME
    assert result["kubernetes_uid"] == "mock-kubernetes-uid"

    api.read_namespaced_job.assert_not_called()


def test_recover_matching_existing_job():
    api = MagicMock()

    api.create_namespaced_job.side_effect = ApiException(
        status=409,
        reason="Already Exists",
    )

    api.read_namespaced_job.return_value = fake_job_response()

    with (
        patch(
            "backend.app.services.kubernetes_jobs.get_kubernetes_client",
            return_value=api,
        ),
        patch(
            "backend.app.services.kubernetes_jobs.client.ApiClient.sanitize_for_serialization",
            return_value=observed_job(),
        ),
    ):
        result = submit_smoke_job(WORKLOAD_ID, dry_run=False)

    assert result["recovered_existing"] is True
    assert result["job_name"] == JOB_NAME
    assert result["kubernetes_uid"] == "mock-kubernetes-uid"

    api.read_namespaced_job.assert_called_once_with(
        name=JOB_NAME,
        namespace=NAMESPACE,
        _request_timeout=15,
    )


def test_reject_mismatched_existing_job():
    api = MagicMock()

    api.create_namespaced_job.side_effect = ApiException(
        status=409,
        reason="Already Exists",
    )

    api.read_namespaced_job.return_value = fake_job_response()

    mismatched_job = observed_job()
    mismatched_job["spec"]["template"]["spec"]["containers"][0][
        "image"
    ] = "unexpected-image"

    with (
        patch(
            "backend.app.services.kubernetes_jobs.get_kubernetes_client",
            return_value=api,
        ),
        patch(
            "backend.app.services.kubernetes_jobs.client.ApiClient.sanitize_for_serialization",
            return_value=mismatched_job,
        ),
    ):
        with pytest.raises(ValueError):
            submit_smoke_job(WORKLOAD_ID, dry_run=False)


def test_reject_unexpected_volume():
    api = MagicMock()

    api.create_namespaced_job.side_effect = ApiException(
        status=409,
        reason="Already Exists",
    )

    api.read_namespaced_job.return_value = fake_job_response()

    modified_job = observed_job()
    modified_job["spec"]["template"]["spec"]["volumes"] = [
        {"name": "unexpected-volume", "emptyDir": {}}
    ]

    with (
        patch(
            "backend.app.services.kubernetes_jobs.get_kubernetes_client",
            return_value=api,
        ),
        patch(
            "backend.app.services.kubernetes_jobs.client.ApiClient.sanitize_for_serialization",
            return_value=modified_job,
        ),
    ):
        with pytest.raises(ValueError):
            submit_smoke_job(WORKLOAD_ID, dry_run=False)


def test_dry_run_conflict_not_recovered():
    api = MagicMock()

    api.create_namespaced_job.side_effect = ApiException(
        status=409,
        reason="Already Exists",
    )

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=api,
    ):
        with pytest.raises(ApiException) as error:
            submit_smoke_job(WORKLOAD_ID, dry_run=True)

    assert error.value.status == 409
    api.read_namespaced_job.assert_not_called()


def test_forbidden_error_not_recovered():
    api = MagicMock()

    api.create_namespaced_job.side_effect = ApiException(
        status=403,
        reason="Forbidden",
    )

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=api,
    ):
        with pytest.raises(ApiException) as error:
            submit_smoke_job(WORKLOAD_ID, dry_run=False)

    assert error.value.status == 403
    api.read_namespaced_job.assert_not_called()


def test_read_existing_job_without_creating_another():
    api = MagicMock()
    api.read_namespaced_job.return_value = fake_job_response()

    with (
        patch(
            "backend.app.services.kubernetes_jobs.get_kubernetes_client",
            return_value=api,
        ),
        patch(
            "backend.app.services.kubernetes_jobs.client.ApiClient.sanitize_for_serialization",
            return_value=observed_job(),
        ),
    ):
        result = read_existing_smoke_job(WORKLOAD_ID)

    assert result["recovered_existing"] is True
    assert result["job_name"] == JOB_NAME
    assert result["kubernetes_uid"] == "mock-kubernetes-uid"

    api.create_namespaced_job.assert_not_called()


def test_missing_existing_job_is_never_recreated():
    api = MagicMock()

    api.read_namespaced_job.side_effect = ApiException(
        status=404,
        reason="Not Found",
    )

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=api,
    ):
        with pytest.raises(ApiException) as error:
            read_existing_smoke_job(WORKLOAD_ID)

    assert error.value.status == 404
    api.create_namespaced_job.assert_not_called()
