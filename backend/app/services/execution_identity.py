
"""Verify Kubernetes execution identity for energy attribution."""

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID


@dataclass(frozen=True, slots=True)
class VerifiedPodExecution:

    job_uid: str
    job_name: str
    pod_uid: str
    pod_name: str
    namespace: str
    node_name: str
    container_name: str
    started_at: datetime
    finished_at: datetime
    phase: str
    exit_code: int


def parse_timestamp(value):

    if not isinstance(value, str):
        raise ValueError("Missing execution timestamp.")

    timestamp = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    if timestamp.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required.")

    return timestamp.astimezone(timezone.utc)


def verify_job_pod(
    job,
    pod,
    *,
    expected_job_uid,
    expected_job_name,
    expected_namespace="carbonflow-jobs",
):
    """Verify trusted Kubernetes API objects."""

    expected_job_uid = str(UUID(expected_job_uid))

    if expected_namespace != "carbonflow-jobs":
        raise ValueError("Unsupported workload namespace.")

    job_meta = job.get("metadata", {})

    if (
        job_meta.get("uid") != expected_job_uid
        or job_meta.get("name") != expected_job_name
        or job_meta.get("namespace") != expected_namespace
    ):
        raise ValueError("Kubernetes Job identity mismatch.")

    terminal_conditions = [
        condition
        for condition in job.get("status", {}).get(
            "conditions", []
        )
        if (
            condition.get("type") in {"Complete", "Failed"}
            and condition.get("status") == "True"
        )
    ]

    if len(terminal_conditions) != 1:
        raise ValueError("Job is not reliably terminal.")

    pod_meta = pod.get("metadata", {})

    if pod_meta.get("namespace") != expected_namespace:
        raise ValueError("Pod namespace mismatch.")

    owners = [
        owner
        for owner in pod_meta.get("ownerReferences", [])
        if owner.get("controller") is True
    ]

    if len(owners) != 1:
        raise ValueError("Missing or ambiguous Pod controller.")

    owner = owners[0]

    if (
        owner.get("apiVersion") != "batch/v1"
        or owner.get("kind") != "Job"
        or owner.get("name") != expected_job_name
        or owner.get("uid") != expected_job_uid
    ):
        raise ValueError("Pod does not belong to expected Job.")

    pod_uid = str(UUID(pod_meta.get("uid", "")))
    pod_name = pod_meta.get("name")

    if not pod_name:
        raise ValueError("Missing Pod name.")

    spec = pod.get("spec", {})
    status = pod.get("status", {})

    phase = status.get("phase")

    if phase not in {"Succeeded", "Failed"}:
        raise ValueError("Pod has not reached terminal status.")

    node_name = spec.get("nodeName")

    if not node_name:
        raise ValueError("Missing Kubernetes node identity.")

    if spec.get("restartPolicy") != "Never":
        raise ValueError("Unsupported restart policy.")

    if spec.get("initContainers") or spec.get(
        "ephemeralContainers"
    ):
        raise ValueError(
            "Additional container types are unsupported."
        )

    containers = spec.get("containers", [])
    statuses = status.get("containerStatuses", [])

    if len(containers) != 1 or len(statuses) != 1:
        raise ValueError(
            "Only single-container Pods are supported."
        )

    container_name = containers[0].get("name")
    container = statuses[0]

    if not container_name:
        raise ValueError("Missing container name.")

    if container.get("name") != container_name:
        raise ValueError("Container identity mismatch.")

    if container.get("restartCount") != 0:
        raise ValueError("Restarted containers are unsupported.")

    terminated = container.get("state", {}).get(
        "terminated"
    )

    if not terminated:
        raise ValueError("Missing terminated container state.")

    started_at = parse_timestamp(
        terminated.get("startedAt")
    )

    finished_at = parse_timestamp(
        terminated.get("finishedAt")
    )

    if finished_at <= started_at:
        raise ValueError("Invalid execution time interval.")

    exit_code = terminated.get("exitCode")

    if type(exit_code) is not int:
        raise ValueError("Missing valid container exit code.")

    if phase == "Succeeded" and exit_code != 0:
        raise ValueError("Inconsistent successful Pod status.")

    return VerifiedPodExecution(
        job_uid=expected_job_uid,
        job_name=expected_job_name,
        pod_uid=pod_uid,
        pod_name=pod_name,
        namespace=expected_namespace,
        node_name=node_name,
        container_name=container_name,
        started_at=started_at,
        finished_at=finished_at,
        phase=phase,
        exit_code=exit_code,
    )
