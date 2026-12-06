"""Prepare isolated fixed-work research Job manifests."""

import argparse
import copy
import json
import re
import tempfile

from decimal import Decimal
from pathlib import Path

from tools import campaign_controller as cc
from tools import campaign_train as ml

from backend.app.services import fixed_work_benchmark as fw


CAMPAIGN = Path("evidence/campaign-v1")

DESTINATION = Path("evidence/fixed-work-v1")

NAMESPACE = "carbonflow-jobs"

SEQUENCE = (500, 1000, 1000, 500, 500, 1000)

SOURCES = {
    500: "C03",
    1000: "C01",
}

EXPECTED_DATABASE = {
    "workloads": 39,
    "workload_runs": 36,
    "workload_energy_measurements": 23,
    "scheduling_decisions": 3,
}


def require(condition, message):

    if not condition:
        raise ValueError(message)


def cpu_millicores(value):

    value = str(value)

    if value.endswith("m"):

        return Decimal(value[:-1])

    return Decimal(value) * 1000


def pinned_image(container, status):

    pattern = r"[^@\s]+@sha256:[0-9a-f]{64}"

    image_id = status["imageID"]

    for prefix in (
        "docker-pullable://",
        "docker://",
        "containerd://",
    ):

        if image_id.startswith(prefix):

            image_id = image_id[len(prefix):]

            break

    if re.fullmatch(pattern, image_id):

        return image_id

    image = container["image"]

    if re.fullmatch(pattern, image):

        require(
            image.endswith(image_id),
            "Archived image digest mismatch",
        )

        return image

    raise ValueError(
        "Archived image does not contain a "
        "reusable repository digest"
    )


def load_source(cpu):

    plan = cc.load(CAMPAIGN / "plan.json")

    source_id = SOURCES[cpu]

    slot = next(
        item for item in plan["experiments"]
        if item["experiment_id"] == source_id
    )

    directory = CAMPAIGN / "runs" / source_id

    quality = cc.validate_completed(
        directory,
        slot,
    )

    require(
        len(quality["checks"]) == 30
        and all(quality["checks"].values()),
        "Source experiment quality failure",
    )

    job = cc.load(
        directory / "kubernetes-job.json"
    )

    pod = cc.load(
        directory / "kubernetes-pod.json"
    )

    execution = cc.load(
        directory / "execution-evidence.json"
    )

    require(
        job["metadata"]["uid"] == execution["job_uid"]
        and pod["metadata"]["uid"] == execution["pod_uid"],
        "Archived Kubernetes identity mismatch",
    )

    require(
        job["metadata"]["namespace"] == NAMESPACE
        and pod["metadata"]["namespace"] == NAMESPACE,
        "Unexpected source namespace",
    )

    require(
        pod["status"]["phase"] == "Succeeded",
        "Source pod did not succeed",
    )

    pod_spec = copy.deepcopy(
        job["spec"]["template"]["spec"]
    )

    containers = pod_spec["containers"]

    require(
        len(containers) == 1,
        "Expected one benchmark container",
    )

    require(
        not pod_spec.get("initContainers"),
        "Unexpected initialization containers",
    )

    require(
        pod_spec["restartPolicy"] == "Never",
        "Unexpected restart policy",
    )

    require(
        not any(
            pod_spec.get(key, False)
            for key in (
                "hostNetwork",
                "hostPID",
                "hostIPC",
            )
        ),
        "Unsafe host namespace configuration",
    )

    container = containers[0]

    require(
        not container.get(
            "securityContext", {}
        ).get("privileged", False),
        "Privileged benchmark container",
    )

    resources = container["resources"]

    require(
        cpu_millicores(
            resources["requests"]["cpu"]
        ) == 250,
        "Unexpected CPU request",
    )

    require(
        cpu_millicores(
            resources["limits"]["cpu"]
        ) == cpu,
        "Unexpected CPU limit",
    )

    require(
        resources["requests"]["memory"] == "64Mi"
        and resources["limits"]["memory"] == "128Mi",
        "Unexpected memory resources",
    )

    statuses = pod["status"]["containerStatuses"]

    require(
        len(statuses) == 1
        and statuses[0]["name"] == container["name"],
        "Container identity mismatch",
    )

    require(
        statuses[0]["state"]["terminated"]["exitCode"] == 0,
        "Source container exit failure",
    )

    image = pinned_image(
        container,
        statuses[0],
    )

    node = execution["node"]

    require(
        pod["spec"]["nodeName"] == node,
        "Source node mismatch",
    )

    return {
        "experiment_id": source_id,
        "cpu": cpu,
        "image": image,
        "node": node,
        "pod_spec": pod_spec,
        "source_manifest_sha256":
            ml.digest(directory / "SHA256SUMS"),
    }


def build_job(source, identifier, hostname):

    require(
        re.fullmatch(r"W0[1-6]", identifier) is not None,
        "Invalid experiment identifier",
    )

    require(
        isinstance(hostname, str) and bool(hostname),
        "Missing node hostname label",
    )

    pod_spec = copy.deepcopy(source["pod_spec"])

    container = pod_spec["containers"][0]

    container["image"] = source["image"]

    container["command"] = ["/bin/sh", "-c"]

    container["args"] = [
        fw.build_fixed_work_script()
    ]

    require(
        not pod_spec.get("nodeName"),
        "Direct node binding is not permitted",
    )

    selector = pod_spec.setdefault(
        "nodeSelector", {}
    )

    require(
        selector.get(
            "kubernetes.io/hostname", hostname
        ) == hostname,
        "Conflicting node selector",
    )

    selector["kubernetes.io/hostname"] = hostname

    pod_spec["restartPolicy"] = "Never"

    if "activeDeadlineSeconds" in pod_spec:

        pod_spec["activeDeadlineSeconds"] = 390

    labels = {
        "carbonflow.io/research-campaign": "fixed-work-v1",
        "carbonflow.io/research-experiment":
            identifier.lower(),
    }

    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": f"carbonflow-fixed-{identifier.lower()}",
            "namespace": NAMESPACE,
            "labels": labels,
        },
        "spec": {
            "parallelism": 1,
            "completions": 1,
            "backoffLimit": 0,
            "activeDeadlineSeconds": 420,
            "ttlSecondsAfterFinished": 3600,
            "template": {
                "metadata": {
                    "labels": dict(labels),
                },
                "spec": pod_spec,
            },
        },
    }


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--hostname",
        required=True,
    )

    args = parser.parse_args()

    require(
        not DESTINATION.exists(),
        "Fixed-work plan already exists",
    )

    require(
        cc.inspect_campaign(CAMPAIGN) is None,
        "Original campaign incomplete",
    )

    sources = {
        cpu: load_source(cpu)
        for cpu in (500, 1000)
    }

    require(
        sources[500]["image"]
        == sources[1000]["image"],
        "Source container images differ",
    )

    require(
        sources[500]["node"]
        == sources[1000]["node"],
        "Source execution nodes differ",
    )

    staging = Path(
        tempfile.mkdtemp(
            prefix=".fixed-work-staging-",
            dir="evidence",
        )
    )

    jobs = staging / "jobs"

    jobs.mkdir(mode=0o700)

    slots = []

    for index, cpu in enumerate(SEQUENCE, start=1):

        identifier = f"W{index:02d}"

        source = sources[cpu]

        job = build_job(
            source,
            identifier,
            args.hostname,
        )

        path = jobs / f"{identifier}.json"

        ml.write_json(path, job)

        slots.append({
            "experiment_id": identifier,
            "pair": (index - 1) // 2 + 1,
            "cpu_limit_millicores": cpu,
            "cpu_request_millicores": 250,
            "memory_request_mib": 64,
            "memory_limit_mib": 128,
            "target_iterations":
                fw.TARGET_ITERATIONS,
            "expected_checksum":
                fw.expected_checksum(
                    fw.TARGET_ITERATIONS
                ),
            "source_experiment":
                source["experiment_id"],
            "source_manifest_sha256":
                source["source_manifest_sha256"],
            "job_name": job["metadata"]["name"],
            "job_manifest": str(
                path.relative_to(staging)
            ),
            "job_manifest_sha256": ml.digest(path),
        })

        print(
            identifier,
            "| CPU:", cpu,
            "| Target:", fw.TARGET_ITERATIONS,
            "| Manifest: PREPARED",
        )

    plan = {
        "campaign_id": "fixed-work-v1",
        "benchmark_version": fw.BENCHMARK_VERSION,
        "parent_campaign": "campaign-v1",
        "parent_plan_sha256": cc.PLAN_HASH,
        "namespace": NAMESPACE,
        "image": sources[500]["image"],
        "node": sources[500]["node"],
        "node_hostname_label": args.hostname,
        "target_iterations": fw.TARGET_ITERATIONS,
        "expected_checksum":
            fw.expected_checksum(fw.TARGET_ITERATIONS),
        "maximum_benchmark_runtime_seconds": 360,
        "maximum_job_runtime_seconds": 420,
        "minimum_idle_observation_seconds": 180,
        "monitoring_interval_seconds": 2,
        "minimum_energy_coverage_percent": 95,
        "maximum_sample_gap_seconds": 3,
        "required_energy_scope":
            "attributed_cpu_package",
        "allow_energy_extrapolation": False,
        "automatic_retries": False,
        "execution_authorized": False,
        "production_qualified": False,
        "database_baseline": EXPECTED_DATABASE,
        "experiments": slots,
    }

    ml.write_json(
        staging / "plan.json",
        plan,
    )

    with (staging / "SHA256SUMS").open("x") as output:

        for path in sorted(staging.rglob("*.json")):

            output.write(
                f"{ml.digest(path)}  "
                f"{path.relative_to(staging)}\n"
            )

    require(
        not DESTINATION.exists(),
        "Destination already exists",
    )

    staging.rename(DESTINATION)

    print("\n===== FIXED-WORK PLAN SUMMARY =====")
    print("Experiments:", len(slots))
    print("CPU500 experiments: 3")
    print("CPU1000 experiments: 3")
    print("Expected checksum:", plan["expected_checksum"])
    print("Container image:", plan["image"])
    print("Execution node:", plan["node"])
    print("Plan SHA256:", ml.digest(
        DESTINATION / "plan.json"
    ))
    print("Execution authorized: False")
    print("FIXED-WORK PLAN PREPARED")


if __name__ == "__main__":
    main()
