
"""
CarbonFlow-Edge Kubernetes Job Controller.

Features:
- Predefined workload execution profiles.
- Resource-limited Kubernetes Jobs.
- Restricted ServiceAccount authentication.
- Version-labelled foreground energy benchmarks.
- Server-side dry-run validation.
- Safe submission and recovery.
- Execution status monitoring.
"""

import os
from pathlib import Path
from uuid import UUID

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from backend.app.services.foreground_benchmark import (
    BENCHMARK_VERSION,
    build_foreground_benchmark_script,
)

from backend.app.services.benchmark_resource_profiles import (
    BASELINE_ENERGY_PROFILE,
    get_benchmark_resource_profile,
    is_benchmark_resource_profile,
)


# ==================================================
# CONFIGURATION
# ==================================================

NAMESPACE = "carbonflow-jobs"
TEST_IMAGE = "busybox:1.36.1"

SMOKE_PROFILE = "smoke"
ENERGY_BENCHMARK_PROFILE = BASELINE_ENERGY_PROFILE

BENCHMARK_VERSION_LABEL = "carbonflow-benchmark-version"

CONFIG_DIR = (
    Path.home()
    / ".config"
    / "carbonflow-edge"
)


# ==================================================
# 1. KUBERNETES JOB IDENTITY
# ==================================================

def build_job_name(
    workload_id: str,
    attempt: int = 1,
) -> str:

    normalized_id = str(UUID(workload_id))

    if type(attempt) is not int:
        raise ValueError(
            "Execution attempt must be an integer."
        )

    if not 1 <= attempt <= 2147483647:
        raise ValueError(
            "Execution attempt is outside the valid range."
        )

    base_name = f"carbonflow-{normalized_id}"

    if attempt == 1:
        return base_name

    return f"{base_name}-a{attempt}"


# ==================================================
# 2. SMOKE TEST PROFILE
# ==================================================

def build_smoke_job(
    workload_id: str,
    attempt: int = 1,
) -> dict:
    """Generate a resource-limited smoke-test Job."""

    normalized_id = str(UUID(workload_id))

    job_name = build_job_name(
        normalized_id,
        attempt,
    )

    return {
        "apiVersion": "batch/v1",
        "kind": "Job",

        "metadata": {
            "name": job_name,
            "namespace": NAMESPACE,
            "labels": {
                "app": "carbonflow-edge",
                "carbonflow-workload-id": normalized_id,
            },
        },

        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": 180,
            "ttlSecondsAfterFinished": 3600,

            "template": {
                "metadata": {
                    "labels": {
                        "app": "carbonflow-edge",
                        "carbonflow-workload-id": normalized_id,
                    },
                },

                "spec": {
                    "serviceAccountName": "carbonflow-workload",
                    "automountServiceAccountToken": False,
                    "restartPolicy": "Never",
                    "enableServiceLinks": False,

                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 10001,
                        "runAsGroup": 10001,
                        "seccompProfile": {
                            "type": "RuntimeDefault",
                        },
                    },

                    "containers": [
                        {
                            "name": "carbonflow-test",
                            "image": TEST_IMAGE,
                            "imagePullPolicy": "IfNotPresent",

                            "command": [
                                "/bin/sh",
                                "-c",
                            ],

                            "args": [
                                (
                                    "echo 'CarbonFlow job started'; "
                                    "sleep 5; "
                                    "echo 'CarbonFlow job completed'"
                                )
                            ],

                            "resources": {
                                "requests": {
                                    "cpu": "100m",
                                    "memory": "64Mi",
                                },
                                "limits": {
                                    "cpu": "250m",
                                    "memory": "128Mi",
                                },
                            },

                            "securityContext": {
                                "allowPrivilegeEscalation": False,
                                "readOnlyRootFilesystem": True,
                                "capabilities": {
                                    "drop": ["ALL"],
                                },
                            },
                        }
                    ],
                },
            },
        },
    }


# ==================================================
# 3. FOREGROUND V2 ENERGY BENCHMARK PROFILE
# ==================================================

def build_energy_benchmark_job(
    workload_id: str,
    attempt: int = 1,
    *,
    profile: str = ENERGY_BENCHMARK_PROFILE,
) -> dict:
    """Build an immutable foreground energy benchmark profile."""

    resource_profile = get_benchmark_resource_profile(profile)

    job = build_smoke_job(
        workload_id,
        attempt,
    )

    labels = job["metadata"]["labels"]

    labels["carbonflow-profile"] = resource_profile.profile_id

    labels[BENCHMARK_VERSION_LABEL] = (
        BENCHMARK_VERSION
    )

    template = job["spec"]["template"]

    template["metadata"]["labels"] = labels.copy()

    container = template["spec"]["containers"][0]

    container["name"] = "energy-benchmark"

    container["args"] = [
        build_foreground_benchmark_script()
    ]

    container["resources"] = (
        resource_profile.kubernetes_resources()
    )

    # Use canonical Kubernetes CPU quantity notation.
    # 1000m and 1 represent the same CPU allocation.
    if resource_profile.cpu_limit_millicores == 1000:

        container["resources"]["limits"]["cpu"] = "1"

    return job


# ==================================================
# 4. PROFILE-AWARE JOB BUILDER
# ==================================================

def build_profile_job(
    workload_id: str,
    attempt: int = 1,
    *,
    profile: str = SMOKE_PROFILE,
) -> dict:

    if profile == SMOKE_PROFILE:
        return build_smoke_job(
            workload_id,
            attempt,
        )

    if profile == ENERGY_BENCHMARK_PROFILE:
        return build_energy_benchmark_job(
            workload_id,
            attempt,
        )

    if is_benchmark_resource_profile(profile):

        return build_energy_benchmark_job(
            workload_id,
            attempt,
            profile=profile,
        )

    raise ValueError(
        "Unsupported workload execution profile."
    )


# ==================================================
# 5. KUBERNETES AUTHENTICATION
# ==================================================

def get_kubernetes_client() -> client.BatchV1Api:
    """
    Connect using the correct runtime identity.

    Local mode:
        Restricted controller credentials.

    Kubernetes mode:
        Mounted ServiceAccount credentials.
    """

    mode = os.getenv(
        "CARBONFLOW_RUNTIME_MODE",
        "local",
    ).strip().lower()

    configuration = client.Configuration()

    if mode == "kubernetes":

        config.load_incluster_config(
            client_configuration=configuration,
            try_refresh_token=True,
        )

    elif mode == "local":

        server_file = CONFIG_DIR / "k8s-server"
        ca_file = CONFIG_DIR / "k8s-ca.crt"
        token_file = CONFIG_DIR / "k8s-controller-token"

        for path in (
            server_file,
            ca_file,
            token_file,
        ):
            if not path.is_file():
                raise FileNotFoundError(
                    f"Missing Kubernetes configuration: {path.name}"
                )

        server = server_file.read_text(
            encoding="utf-8"
        ).strip()

        token = token_file.read_text(
            encoding="utf-8"
        ).strip()

        if not server.startswith("https://"):
            raise ValueError(
                "A secure Kubernetes API URL is required."
            )

        if not token:
            raise ValueError(
                "Kubernetes controller token is empty."
            )

        configuration.host = server
        configuration.verify_ssl = True
        configuration.ssl_ca_cert = str(ca_file)

        configuration.api_key = {
            "authorization": f"Bearer {token}"
        }

    else:

        raise ValueError(
            f"Unsupported Kubernetes runtime mode: {mode}"
        )

    api_client = client.ApiClient(configuration)

    return client.BatchV1Api(api_client)


# ==================================================
# 6. JOB CONFIGURATION VERIFICATION
# ==================================================

def _contains_expected(actual, expected):
    """Check whether all required configuration fields match."""

    if isinstance(expected, dict):

        return (
            isinstance(actual, dict)
            and all(
                key in actual
                and _contains_expected(
                    actual[key],
                    value,
                )
                for key, value in expected.items()
            )
        )

    if isinstance(expected, list):

        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(
                _contains_expected(a, e)
                for a, e in zip(actual, expected)
            )
        )

    return actual == expected


def verify_existing_smoke_job(
    job,
    expected_definition,
):
    """Verify Job identity and predefined configuration."""

    observed = client.ApiClient().sanitize_for_serialization(
        job
    )

    expected = {
        "metadata": expected_definition["metadata"],
        "spec": expected_definition["spec"],
    }

    if not _contains_expected(
        observed,
        expected,
    ):
        raise ValueError(
            "Existing Kubernetes Job does not match "
            "the expected smoke-test definition."
        )

    metadata = observed.get("metadata", {})

    if not metadata.get("uid"):
        raise ValueError(
            "Existing Kubernetes Job has no UID."
        )

    pod_spec = observed["spec"]["template"]["spec"]

    if (
        pod_spec.get("initContainers")
        or pod_spec.get("volumes")
    ):
        raise ValueError(
            "Existing Job contains unexpected Pod resources."
        )

    if any(
        pod_spec.get(field) is True
        for field in (
            "hostNetwork",
            "hostPID",
            "hostIPC",
        )
    ):
        raise ValueError(
            "Existing Job requests unexpected host access."
        )


# ==================================================
# 7. PROFILE-AWARE JOB SUBMISSION
# ==================================================

def submit_smoke_job(
    workload_id: str,
    *,
    dry_run: bool = True,
    attempt: int = 1,
    profile: str = SMOKE_PROFILE,
) -> dict:
    """
    Submit a predefined workload Job.

    Recover an existing matching Job on a real
    Kubernetes name conflict.
    """

    job_definition = build_profile_job(
        workload_id,
        attempt=attempt,
        profile=profile,
    )

    batch_api = get_kubernetes_client()

    recovered_existing = False

    try:

        response = batch_api.create_namespaced_job(
            namespace=NAMESPACE,
            body=job_definition,
            dry_run="All" if dry_run else None,
            _request_timeout=15,
        )

    except ApiException as error:

        if dry_run or error.status != 409:
            raise

        expected_name = job_definition["metadata"]["name"]

        response = batch_api.read_namespaced_job(
            name=expected_name,
            namespace=NAMESPACE,
            _request_timeout=15,
        )

        verify_existing_smoke_job(
            response,
            job_definition,
        )

        recovered_existing = True

    if (
        is_benchmark_resource_profile(profile)
        and not recovered_existing
        and not dry_run
    ):
        verify_existing_smoke_job(
            response,
            job_definition,
        )

    return {
        "job_name": response.metadata.name,
        "namespace": response.metadata.namespace,
        "kubernetes_uid": response.metadata.uid,
        "dry_run": dry_run,
        "submitted": not dry_run,
        "recovered_existing": recovered_existing,
    }


# ==================================================
# 8. PROFILE-AWARE JOB RECOVERY
# ==================================================

def read_existing_smoke_job(
    workload_id: str,
    *,
    attempt: int = 1,
    profile: str = SMOKE_PROFILE,
) -> dict:
    """
    Read and verify an existing workload Job.

    Never create a Kubernetes Job.
    Propagate missing Job errors to the caller.
    """

    normalized_id = str(UUID(workload_id))

    expected = build_profile_job(
        normalized_id,
        attempt=attempt,
        profile=profile,
    )

    job_name = expected["metadata"]["name"]

    batch_api = get_kubernetes_client()

    job = batch_api.read_namespaced_job(
        name=job_name,
        namespace=NAMESPACE,
        _request_timeout=15,
    )

    verify_existing_smoke_job(
        job,
        expected,
    )

    return {
        "job_name": job.metadata.name,
        "namespace": job.metadata.namespace,
        "kubernetes_uid": job.metadata.uid,
        "dry_run": False,
        "submitted": True,
        "recovered_existing": True,
    }


# ==================================================
# 9. KUBERNETES EXECUTION STATUS
# ==================================================

def get_smoke_job_status(
    workload_id: str,
    *,
    attempt: int = 1,
) -> dict:
    """Retrieve Kubernetes execution status without modifying MySQL."""

    normalized_id = str(UUID(workload_id))

    job_name = build_job_name(
        normalized_id,
        attempt,
    )

    batch_api = get_kubernetes_client()

    try:

        job = batch_api.read_namespaced_job(
            name=job_name,
            namespace=NAMESPACE,
            _request_timeout=15,
        )

    except ApiException as error:

        if error.status == 404:

            return {
                "workload_id": normalized_id,
                "job_name": job_name,
                "namespace": NAMESPACE,
                "status": "not_found",
                "failure_reason": None,
            }

        raise

    job_status = job.status

    active = job_status.active or 0
    succeeded = job_status.succeeded or 0
    failed = job_status.failed or 0

    conditions = job_status.conditions or []

    complete_condition = next(
        (
            condition
            for condition in conditions
            if condition.type == "Complete"
            and condition.status == "True"
        ),
        None,
    )

    failed_condition = next(
        (
            condition
            for condition in conditions
            if condition.type == "Failed"
            and condition.status == "True"
        ),
        None,
    )

    if complete_condition is not None:
        state = "succeeded"

    elif failed_condition is not None:
        state = "failed"

    elif active > 0:
        state = "running"

    else:
        state = "pending"

    failure_reason = None

    if failed_condition is not None:

        reason = failed_condition.reason
        message = failed_condition.message

        if reason and message:
            failure_reason = f"{reason}: {message}"

        else:
            failure_reason = (
                reason
                or message
                or "Kubernetes Job reported failure."
            )

        failure_reason = failure_reason[:500]

    return {
        "workload_id": normalized_id,
        "job_name": job_name,
        "namespace": NAMESPACE,
        "kubernetes_uid": job.metadata.uid,
        "status": state,
        "active": active,
        "succeeded": succeeded,
        "failed": failed,
        "failure_reason": failure_reason,
        "submitted_at": job.metadata.creation_timestamp,
        "started_at": job_status.start_time,
        "finished_at": job_status.completion_time,
    }
