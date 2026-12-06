
"""
CarbonFlow-Edge execution attempt identity tests.

No real Kubernetes or MySQL operations.
"""

import pytest

from backend.app.services.kubernetes_jobs import (
    build_job_name,
    build_smoke_job,
)


WORKLOAD_ID = "50771ad6-db2b-4340-adcb-d5175336253b"

BASE_NAME = f"carbonflow-{WORKLOAD_ID}"


def test_first_attempt_preserves_legacy_name():

    assert build_job_name(WORKLOAD_ID) == BASE_NAME

    assert build_job_name(
        WORKLOAD_ID, 1
    ) == BASE_NAME


@pytest.mark.parametrize("attempt", [2, 3, 10])
def test_retry_attempt_has_unique_name(attempt):

    assert build_job_name(
        WORKLOAD_ID,
        attempt,
    ) == f"{BASE_NAME}-a{attempt}"


@pytest.mark.parametrize(
    "attempt",
    [0, -1, 1.5, True, "2", 2147483648],
)
def test_invalid_attempt_is_rejected(attempt):

    with pytest.raises(ValueError):
        build_job_name(
            WORKLOAD_ID,
            attempt,
        )


def test_maximum_attempt_name_length():

    name = build_job_name(
        WORKLOAD_ID,
        2147483647,
    )

    assert len(name) <= 63


def test_job_builder_uses_attempt_identity():

    first_job = build_smoke_job(
        WORKLOAD_ID,
        attempt=1,
    )

    second_job = build_smoke_job(
        WORKLOAD_ID,
        attempt=2,
    )

    assert first_job["metadata"]["name"] == BASE_NAME

    assert second_job["metadata"]["name"] == (
        f"{BASE_NAME}-a2"
    )

    assert (
        first_job["metadata"]["name"]
        != second_job["metadata"]["name"]
    )


from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from kubernetes.client.rest import ApiException

from backend.app.services.kubernetes_jobs import (
    NAMESPACE,
    submit_smoke_job,
    read_existing_smoke_job,
    get_smoke_job_status,
)


ATTEMPT_TWO_NAME = f"{BASE_NAME}-a2"


def make_attempt_two_job():
    return SimpleNamespace(
        metadata=SimpleNamespace(
            name=ATTEMPT_TWO_NAME,
            namespace=NAMESPACE,
            uid="attempt-two-uid",
            creation_timestamp=None,
        ),
        status=SimpleNamespace(
            active=0,
            succeeded=1,
            failed=0,
            conditions=[
                SimpleNamespace(
                    type="Complete",
                    status="True",
                )
            ],
            start_time=None,
            completion_time=None,
        ),
    )


def test_submit_second_attempt():

    api = MagicMock()

    api.create_namespaced_job.return_value = (
        make_attempt_two_job()
    )

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=api,
    ):
        result = submit_smoke_job(
            WORKLOAD_ID,
            attempt=2,
            dry_run=False,
        )

    body = api.create_namespaced_job.call_args.kwargs[
        "body"
    ]

    assert body["metadata"]["name"] == ATTEMPT_TWO_NAME
    assert result["job_name"] == ATTEMPT_TWO_NAME
    assert result["kubernetes_uid"] == "attempt-two-uid"


def test_recover_second_attempt():

    api = MagicMock()

    api.read_namespaced_job.return_value = (
        make_attempt_two_job()
    )

    observed = build_smoke_job(
        WORKLOAD_ID,
        attempt=2,
    )

    observed["metadata"]["uid"] = "attempt-two-uid"

    with (
        patch(
            "backend.app.services.kubernetes_jobs.get_kubernetes_client",
            return_value=api,
        ),
        patch(
            "backend.app.services.kubernetes_jobs.client.ApiClient.sanitize_for_serialization",
            return_value=observed,
        ),
    ):
        result = read_existing_smoke_job(
            WORKLOAD_ID,
            attempt=2,
        )

    assert result["recovered_existing"] is True
    assert result["job_name"] == ATTEMPT_TWO_NAME

    api.read_namespaced_job.assert_called_once_with(
        name=ATTEMPT_TWO_NAME,
        namespace=NAMESPACE,
        _request_timeout=15,
    )

    api.create_namespaced_job.assert_not_called()


def test_read_second_attempt_status():

    api = MagicMock()

    api.read_namespaced_job.return_value = (
        make_attempt_two_job()
    )

    with patch(
        "backend.app.services.kubernetes_jobs.get_kubernetes_client",
        return_value=api,
    ):
        result = get_smoke_job_status(
            WORKLOAD_ID,
            attempt=2,
        )

    assert result["status"] == "succeeded"
    assert result["job_name"] == ATTEMPT_TWO_NAME
    assert result["kubernetes_uid"] == "attempt-two-uid"

    api.read_namespaced_job.assert_called_once_with(
        name=ATTEMPT_TWO_NAME,
        namespace=NAMESPACE,
        _request_timeout=15,
    )


def test_second_attempt_submission_conflict():

    api = MagicMock()

    api.create_namespaced_job.side_effect = ApiException(
        status=409,
        reason="Already Exists",
    )

    api.read_namespaced_job.return_value = (
        make_attempt_two_job()
    )

    observed = build_smoke_job(
        WORKLOAD_ID,
        attempt=2,
    )

    observed["metadata"]["uid"] = "attempt-two-uid"

    with (
        patch(
            "backend.app.services.kubernetes_jobs.get_kubernetes_client",
            return_value=api,
        ),
        patch(
            "backend.app.services.kubernetes_jobs.client.ApiClient.sanitize_for_serialization",
            return_value=observed,
        ),
    ):
        result = submit_smoke_job(
            WORKLOAD_ID,
            attempt=2,
            dry_run=False,
        )

    assert result["recovered_existing"] is True
    assert result["job_name"] == ATTEMPT_TWO_NAME

    api.read_namespaced_job.assert_called_once_with(
        name=ATTEMPT_TWO_NAME,
        namespace=NAMESPACE,
        _request_timeout=15,
    )
