"""
Read verified workload execution identities from Kubernetes.

Expanded benchmark profiles require deterministic Job
configuration and actual Pod configuration verification.

Historical execution lookup behavior is preserved.
"""

from uuid import UUID

from kubernetes import client

from .kubernetes_jobs import (
    get_kubernetes_client,
    build_profile_job,
    verify_existing_smoke_job,
    _contains_expected,
)

from .execution_identity import verify_job_pod

from .benchmark_resource_profiles import (
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


STRICT_RESOURCE_PROFILES = (
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


def requires_resource_verification(run) -> bool:
    """
    Apply strict resource verification to the expanded
    benchmark profiles.

    Preserve historical smoke and baseline lookup behavior.
    """

    return (
        getattr(run, "execution_profile", None)
        in STRICT_RESOURCE_PROFILES
    )


def verify_benchmark_pod_configuration(
    pod: dict,
    expected_job: dict,
) -> None:
    """Verify the actual Pod against its expected configuration."""

    template = expected_job["spec"]["template"]

    expected_labels = template["metadata"]["labels"]

    observed_metadata = pod.get("metadata") or {}

    observed_labels = observed_metadata.get("labels") or {}

    if not _contains_expected(
        observed_labels,
        expected_labels,
    ):
        raise ValueError(
            "Benchmark Pod profile labels mismatch."
        )

    expected_spec = template["spec"]

    observed_spec = pod.get("spec") or {}

    if not _contains_expected(
        observed_spec,
        expected_spec,
    ):
        raise ValueError(
            "Benchmark Pod configuration mismatch."
        )

    if (
        observed_spec.get("initContainers")
        or observed_spec.get("ephemeralContainers")
        or observed_spec.get("volumes")
    ):
        raise ValueError(
            "Benchmark Pod contains unexpected resources."
        )

    if any(
        observed_spec.get(field) is True
        for field in (
            "hostNetwork",
            "hostPID",
            "hostIPC",
        )
    ):
        raise ValueError(
            "Benchmark Pod requests unexpected host access."
        )

    expected_containers = expected_spec["containers"]

    observed_containers = (
        observed_spec.get("containers") or []
    )

    if len(observed_containers) != 1:
        raise ValueError(
            "Expected exactly one benchmark container."
        )

    expected_resources = (
        expected_containers[0]["resources"]
    )

    observed_resources = (
        observed_containers[0].get("resources") or {}
    )

    for field in ("requests", "limits"):

        if (
            observed_resources.get(field)
            != expected_resources[field]
        ):
            raise ValueError(
                f"Benchmark container resource {field} mismatch."
            )


def get_verified_run_pod(run):
    """Resolve a trusted database execution to its actual Pod."""

    if run.status not in {"succeeded", "failed"}:
        raise ValueError("Execution is not terminal.")

    if run.namespace != "carbonflow-jobs":
        raise ValueError("Unsupported execution namespace.")

    if not run.kubernetes_uid:
        raise ValueError("Execution has no Kubernetes UID.")

    job_uid = str(UUID(run.kubernetes_uid))

    if not run.job_name:
        raise ValueError("Missing Kubernetes Job name.")

    # Reconstruct the expected configuration for the
    # new immutable resource profiles.

    expected_job = None

    if requires_resource_verification(run):

        expected_job = build_profile_job(
            run.workload_id,
            attempt=run.attempt,
            profile=run.execution_profile,
        )

        if (
            expected_job["metadata"]["name"]
            != run.job_name
        ):
            raise ValueError(
                "Stored benchmark Job name mismatch."
            )

    batch_api = get_kubernetes_client()

    api_client = batch_api.api_client

    try:

        core_api = client.CoreV1Api(api_client)

        job_object = batch_api.read_namespaced_job(
            name=run.job_name,
            namespace=run.namespace,
            _request_timeout=(3, 10),
        )

        job = api_client.sanitize_for_serialization(
            job_object
        )

        metadata = job.get("metadata", {})

        if (
            metadata.get("uid") != job_uid
            or metadata.get("name") != run.job_name
            or metadata.get("namespace") != run.namespace
        ):
            raise ValueError("Stored Job identity mismatch.")

        # Verify the expected Job resource profile before
        # inspecting the actual execution Pod.

        if expected_job is not None:

            verify_existing_smoke_job(
                job,
                expected_job,
            )

        conditions = [
            condition["type"]
            for condition in (
                job.get("status", {}).get("conditions") or []
            )
            if (
                condition.get("type") in {"Complete", "Failed"}
                and condition.get("status") == "True"
            )
        ]

        expected_condition = (
            "Complete"
            if run.status == "succeeded"
            else "Failed"
        )

        if conditions != [expected_condition]:
            raise ValueError("Database and Job status mismatch.")

        pod_list = core_api.list_namespaced_pod(
            namespace=run.namespace,
            label_selector=(
                "batch.kubernetes.io/controller-uid="
                f"{job_uid}"
            ),
            _request_timeout=(3, 10),
        )

        page = api_client.sanitize_for_serialization(
            pod_list
        )

        if (page.get("metadata") or {}).get("continue"):
            raise ValueError("Incomplete Pod list.")

        pods = page.get("items") or []

        if len(pods) != 1:
            raise ValueError(
                "Expected exactly one Pod for this execution."
            )

        pod = pods[0]

        # Verify the actual Pod configuration for the
        # expanded benchmark resource profiles.

        if expected_job is not None:

            verify_benchmark_pod_configuration(
                pod,
                expected_job,
            )

        # Preserve the existing Job and Pod identity checks.

        identity = verify_job_pod(
            job,
            pod,
            expected_job_uid=job_uid,
            expected_job_name=run.job_name,
            expected_namespace=run.namespace,
        )

        expected_phase = (
            "Succeeded"
            if run.status == "succeeded"
            else "Failed"
        )

        if identity.phase != expected_phase:
            raise ValueError("Job and Pod status mismatch.")

        return identity

    finally:

        api_client.close()
