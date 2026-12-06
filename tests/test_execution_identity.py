
"""Tests for Kubernetes execution identity verification."""

from uuid import uuid4

import pytest

from backend.app.services.execution_identity import (
    verify_job_pod,
)


JOB_UID = str(uuid4())
POD_UID = str(uuid4())
JOB_NAME = "carbonflow-test-job"
NAMESPACE = "carbonflow-jobs"


@pytest.fixture
def objects():

    job = {
        "metadata": {
            "uid": JOB_UID,
            "name": JOB_NAME,
            "namespace": NAMESPACE,
        },
        "status": {
            "conditions": [
                {
                    "type": "Complete",
                    "status": "True",
                }
            ]
        },
    }

    pod = {
        "metadata": {
            "uid": POD_UID,
            "name": "carbonflow-test-job-pod",
            "namespace": NAMESPACE,
            "ownerReferences": [
                {
                    "apiVersion": "batch/v1",
                    "kind": "Job",
                    "name": JOB_NAME,
                    "uid": JOB_UID,
                    "controller": True,
                }
            ],
        },
        "spec": {
            "nodeName": "test-node",
            "restartPolicy": "Never",
            "containers": [
                {"name": "benchmark"}
            ],
        },
        "status": {
            "phase": "Succeeded",
            "containerStatuses": [
                {
                    "name": "benchmark",
                    "restartCount": 0,
                    "state": {
                        "terminated": {
                            "exitCode": 0,
                            "startedAt": "2026-11-24T12:52:46Z",
                            "finishedAt": "2026-11-24T12:54:46Z",
                        }
                    },
                }
            ],
        },
    }

    return job, pod


def verify(job, pod):

    return verify_job_pod(
        job,
        pod,
        expected_job_uid=JOB_UID,
        expected_job_name=JOB_NAME,
        expected_namespace=NAMESPACE,
    )


def test_valid_execution(objects):

    job, pod = objects
    result = verify(job, pod)

    assert result.job_uid == JOB_UID
    assert result.pod_uid == POD_UID
    assert result.node_name == "test-node"
    assert result.exit_code == 0

    assert (
        result.finished_at - result.started_at
    ).total_seconds() == 120


def test_failed_execution(objects):

    job, pod = objects

    job["status"]["conditions"][0]["type"] = "Failed"

    pod["status"]["phase"] = "Failed"

    pod["status"]["containerStatuses"][0][
        "state"
    ]["terminated"]["exitCode"] = 1

    result = verify(job, pod)

    assert result.phase == "Failed"
    assert result.exit_code == 1


@pytest.mark.parametrize(
    "object_index,path,value",
    [
        (
            0,
            ("metadata", "uid"),
            str(uuid4()),
        ),
        (
            0,
            ("metadata", "namespace"),
            "other-namespace",
        ),
        (
            0,
            ("status", "conditions"),
            [],
        ),
        (
            1,
            ("metadata", "ownerReferences", 0, "uid"),
            str(uuid4()),
        ),
        (
            1,
            ("metadata", "ownerReferences", 0, "controller"),
            False,
        ),
        (
            1,
            ("metadata", "ownerReferences", 0, "name"),
            "unrelated-job",
        ),
        (
            1,
            ("metadata", "namespace"),
            "other-namespace",
        ),
        (
            1,
            ("status", "phase"),
            "Running",
        ),
        (
            1,
            ("status", "containerStatuses", 0, "restartCount"),
            1,
        ),
        (
            1,
            (
                "status",
                "containerStatuses",
                0,
                "state",
                "terminated",
                "finishedAt",
            ),
            "2026-11-24T12:50:00Z",
        ),
        (
            1,
            ("spec", "nodeName"),
            None,
        ),
        (
            1,
            ("spec", "restartPolicy"),
            "OnFailure",
        ),
    ],
)
def test_invalid_identity(
    objects, object_index, path, value
):

    target = objects[object_index]

    for key in path[:-1]:
        target = target[key]

    target[path[-1]] = value

    with pytest.raises(ValueError):
        verify(*objects)


# Kubernetes API lookup integration tests

from types import SimpleNamespace
from unittest.mock import Mock

from kubernetes.client.exceptions import ApiException

from backend.app.services import execution_lookup


@pytest.fixture
def lookup_environment(monkeypatch, objects):

    job, pod = objects

    run = SimpleNamespace(
        status="succeeded",
        namespace=NAMESPACE,
        job_name=JOB_NAME,
        kubernetes_uid=JOB_UID,
    )

    batch_api = Mock()
    core_api = Mock()

    batch_api.read_namespaced_job.return_value = job

    batch_api.api_client.sanitize_for_serialization.side_effect = (
        lambda obj: obj
    )

    core_api.list_namespaced_pod.return_value = {
        "metadata": {},
        "items": [pod],
    }

    monkeypatch.setattr(
        execution_lookup,
        "get_kubernetes_client",
        lambda: batch_api,
    )

    monkeypatch.setattr(
        execution_lookup.client,
        "CoreV1Api",
        lambda api_client: core_api,
    )

    return run, batch_api, core_api


def test_lookup_valid_run(lookup_environment):

    run, batch_api, core_api = lookup_environment

    result = execution_lookup.get_verified_run_pod(run)

    assert result.job_uid == JOB_UID
    assert result.pod_uid == POD_UID

    core_api.list_namespaced_pod.assert_called_once_with(
        namespace=NAMESPACE,
        label_selector=(
            f"batch.kubernetes.io/controller-uid={JOB_UID}"
        ),
        _request_timeout=(3, 10),
    )

    batch_api.api_client.close.assert_called_once()


@pytest.mark.parametrize("pod_count", [0, 2])
def test_lookup_ambiguous_pods(
    lookup_environment, pod_count
):

    run, batch_api, core_api = lookup_environment

    page = core_api.list_namespaced_pod.return_value
    page["items"] = page["items"] * pod_count

    with pytest.raises(ValueError):
        execution_lookup.get_verified_run_pod(run)

    batch_api.api_client.close.assert_called_once()


def test_lookup_job_uid_mismatch(lookup_environment):

    run, batch_api, core_api = lookup_environment

    batch_api.read_namespaced_job.return_value[
        "metadata"
    ]["uid"] = str(uuid4())

    with pytest.raises(ValueError):
        execution_lookup.get_verified_run_pod(run)

    core_api.list_namespaced_pod.assert_not_called()


def test_lookup_status_mismatch(lookup_environment):

    run, batch_api, _ = lookup_environment

    batch_api.read_namespaced_job.return_value[
        "status"
    ]["conditions"][0]["type"] = "Failed"

    with pytest.raises(ValueError):
        execution_lookup.get_verified_run_pod(run)


def test_lookup_nonterminal_run(lookup_environment):

    run, batch_api, _ = lookup_environment

    run.status = "running"

    with pytest.raises(ValueError):
        execution_lookup.get_verified_run_pod(run)

    batch_api.read_namespaced_job.assert_not_called()


def test_lookup_expired_job(lookup_environment):

    run, batch_api, _ = lookup_environment

    batch_api.read_namespaced_job.side_effect = (
        ApiException(status=404, reason="NotFound")
    )

    with pytest.raises(ApiException) as error:
        execution_lookup.get_verified_run_pod(run)

    assert error.value.status == 404

    batch_api.api_client.close.assert_called_once()


def test_lookup_incomplete_pod_list(lookup_environment):

    run, _, core_api = lookup_environment

    core_api.list_namespaced_pod.return_value[
        "metadata"
    ]["continue"] = "next-page"

    with pytest.raises(ValueError):
        execution_lookup.get_verified_run_pod(run)
