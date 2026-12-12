"""Placement and runtime selection for the fixed physical FP32 workload."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path


from backend.app.services import scheduler_placement as placement
from backend.app.services.scheduling_constraints import (
    ExecutionCandidate, SchedulingNode, WorkloadConstraints,
)
from backend.app.services.scheduler_research import STATE
from backend.app.services.unified_scheduler import select_unified
from backend.app.services.which_scheduler import WhichProfileOption

CPU = "research-k8s-cpu"
CUDA = "research-k8s-cuda"
PROFILES = {CPU: "cpu", CUDA: "cuda"}
EQUIVALENCE = "fp32-container-1536-768-2threads"
GPU_RESOURCE = "nvidia.com/gpu"
EVIDENCE = Path(__file__).resolve().parents[3] / "research" / "which"


def environments():
    configured = json.loads((EVIDENCE / "physical-container-environment.json").read_text())["nodes"]
    by_uid = {node["node_uid"]: node for node in configured}
    if len(by_uid) != len(configured) or len({node["hostname"] for node in configured}) != len(configured):
        raise ValueError("Duplicate qualified node identity")
    return by_uid


def load_measurements(environment):
    filename = environment["measurements_file"]
    if Path(filename).name != filename or not filename.endswith(".json"):
        raise ValueError("Invalid measurement evidence filename")
    evidence = (EVIDENCE / filename).read_bytes()
    if hashlib.sha256(evidence).hexdigest() != environment["evidence_sha256"]:
        raise ValueError("Container evidence failed integrity verification")
    return json.loads(evidence)


def select_container(snapshot, now, deadline, profiles, *, green_cores=False):
    """Use conservative end-to-end bounds on the measured node identity."""
    if not 0 <= (now.timestamp() - snapshot["collected_at"]) <= 120:
        raise ValueError("Kubernetes inventory expired")
    qualified = environments()
    options = []
    by_name = {node["metadata"]["name"]: node for node in snapshot["nodes"]}
    for entry in placement.inventory(snapshot["nodes"], snapshot["pods"]):
        raw = by_name[entry["node"]]
        metadata = raw["metadata"]
        hostname = entry["labels"].get("kubernetes.io/hostname")
        environment = qualified.get(metadata.get("uid"))
        if (
            not entry["eligible_basic"] or entry["free"]["pods"] < 1
            or environment is None or entry["node"] != environment["node_name"]
            or (green_cores and not environment.get("efficiency_cores"))
            or hostname != environment["hostname"]
            or sum(
                node["metadata"].get("labels", {}).get("kubernetes.io/hostname") == hostname
                for node in snapshot["nodes"]
            ) != 1
        ):
            continue
        if not any(
            environment["image"] in image.get("names", ())
            for image in raw["status"].get("images", ())
        ):
            continue
        gpu_used = sum(
            sum(
                placement.quantity(container.get("resources", {}).get("requests", {}).get(GPU_RESOURCE, "0"))
                for container in pod["spec"].get("containers", []) + pod["spec"].get("initContainers", [])
            )
            for pod in snapshot["pods"]
            if placement.active(pod) and pod["spec"].get("nodeName") == entry["node"]
        )
        gpu_free = placement.quantity(raw["status"]["allocatable"].get(GPU_RESOURCE, "0")) - gpu_used
        node = SchedulingNode(
            entry["node"], entry["labels"].get("topology.kubernetes.io/region", "IN-SO"),
            True, int(entry["free"]["cpu"] * 1000), int(entry["free"]["memory"] / 2**20),
            {CPU, CUDA} if gpu_free >= 1 else {CPU},
        )
        measurements = load_measurements(environment)
        for profile in profiles:
            if green_cores and profile != CPU:
                continue
            device = PROFILES[profile]
            matched = [
                row["end_to_end_seconds"] for row in measurements
                if row["device"] == device and row["job"].startswith("pair-")
                and row["outputs_match"] is True and row["image_id"] == environment["image"]
            ]
            if len(matched) != 3:
                raise ValueError("Incomplete matched container profiles")
            options.append(WhichProfileOption(
                ExecutionCandidate(f"{entry['node']}/{profile}", node, profile, now, ceil(max(matched))),
                EQUIVALENCE, None,
            ))
    workload = WorkloadConstraints(EQUIVALENCE, "flexible", 2000, 2048, False, set(profiles), deadline)
    return select_unified(workload, options, (), now, workload_equivalence_key=EQUIVALENCE)


def recommend(deadline_seconds, profiles=tuple(PROFILES), *, now=None, green_cores=False):
    now = now or datetime.now(timezone.utc)
    snapshot = json.loads((STATE / "measured-inventory.json").read_text())
    deadline = now + timedelta(seconds=deadline_seconds)
    result = select_container(snapshot, now, deadline, profiles, green_cores=green_cores)
    selected = result.recommended_candidate
    if selected is None:
        return None
    candidate = selected.candidate
    return {
        "profile": candidate.execution_profile,
        "node": candidate.node.node_name,
        "region": candidate.node.region,
        "estimated_end_to_end_seconds": candidate.estimated_runtime_seconds,
        "deadline": deadline.timestamp(),
        "reason": result.decision_reason,
        "green_cores": green_cores,
    }


def configure_job(manifest, selection, now):
    profile = selection["profile"]
    matches = [node for node in environments().values() if node["node_name"] == selection["node"]]
    if len(matches) != 1:
        raise ValueError("Measured node identity changed")
    environment = matches[0]
    from backend.app.controlled_execution import MEASURED_NAMESPACE

    manifest["metadata"]["namespace"] = MEASURED_NAMESPACE
    pod = manifest["spec"]["template"]["spec"]
    pod["nodeSelector"] = {"kubernetes.io/hostname": environment["hostname"]}
    container = pod["containers"][0]
    program = Path(__file__).with_name("fp32_container_workload.py.txt").read_text()
    if selection["green_cores"]:
        cores = environment["efficiency_cores"]
        if profile != CPU or len(cores) < 2 or any(type(core) is not int or core < 0 for core in cores):
            raise ValueError("Unqualified affinity policy")
        program = (
            "import os\n"
            "affinity = os.sched_getaffinity(0)\n"
            "print('CarbonFlow observed CPU affinity:', sorted(affinity), flush=True)\n"
            f"if len(affinity) != 2 or not affinity.issubset({cores!r}):\n"
            "    raise SystemExit(78)\n"
        ) + program
    container.update(
        image=environment["image"],
        imagePullPolicy="Never",
        command=["python", "-c", program],
        env=[
            {"name": "CF_DEVICE", "value": PROFILES[profile]},
            {"name": "HOME", "value": "/tmp"},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        ],
    )
    resources = {"cpu": "2", "memory": "2Gi"}
    if profile == CUDA:
        resources[GPU_RESOURCE] = "1"
        pod["runtimeClassName"] = "nvidia"
    container["resources"] = {"requests": dict(resources), "limits": dict(resources)}
    manifest["spec"]["activeDeadlineSeconds"] = min(110, int(selection["deadline"] - now))
    if manifest["spec"]["activeDeadlineSeconds"] < selection["estimated_end_to_end_seconds"]:
        raise ValueError("Measured workload deadline expired")
    return manifest
