from datetime import datetime, timedelta, timezone
import json

import pytest

from backend.app.controlled_execution import MEASURED_NAMESPACE, job_manifest
from backend.app.services import measured_container as measured
from tools.measured_deployment import deployment


@pytest.fixture
def inventory():
    environment = next(iter(measured.environments().values()))
    return {
        "collected_at": 100,
        "nodes": [{
            "metadata": {
                "name": environment["node_name"], "uid": environment["node_uid"],
                "labels": {"kubernetes.io/hostname": environment["hostname"]},
            },
            "status": {
                "conditions": [{"type": "Ready", "status": "True"}],
                "allocatable": {"cpu": "2", "memory": "2Gi", "pods": "10", measured.GPU_RESOURCE: "1"},
                "images": [{"names": [environment["image"]]}],
            },
        }],
        "pods": [],
    }


def select(inventory, seconds, *, green=False):
    now = datetime.fromtimestamp(101, timezone.utc)
    result = measured.select_container(
        inventory, now, now + timedelta(seconds=seconds), tuple(measured.PROFILES), green_cores=green,
    )
    return result.recommended_candidate


def test_physical_runtime_bounds_and_green_constraint(inventory):
    assert select(inventory, 10) is None
    assert select(inventory, 11).candidate.execution_profile == measured.CUDA
    assert select(inventory, 86, green=True) is None
    assert select(inventory, 87, green=True).candidate.execution_profile == measured.CPU
    inventory["nodes"][0]["metadata"]["uid"] = "replacement-node"
    assert select(inventory, 120) is None


def test_gpu_unavailable_from_existing_pod_request(inventory):
    inventory["pods"].append({
        "spec": {
            "nodeName": inventory["nodes"][0]["metadata"]["name"],
            "containers": [{"resources": {"requests": {measured.GPU_RESOURCE: "1"}}}],
        },
        "status": {"phase": "Running"},
    })
    assert select(inventory, 120).candidate.execution_profile == measured.CPU


def test_green_job_and_admission_share_the_fixed_program(inventory):
    selection = {
        "profile": measured.CPU, "node": inventory["nodes"][0]["metadata"]["name"],
        "estimated_end_to_end_seconds": 87, "deadline": 220, "green_cores": True,
    }
    manifest = job_manifest("a" * 32, selection, 100)
    assert manifest["metadata"]["namespace"] == MEASURED_NAMESPACE
    pod = manifest["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert "os.sched_getaffinity(0)" in container["command"][2]
    assert container["resources"]["requests"] == container["resources"]["limits"]
    assert pod["automountServiceAccountToken"] is False
    policy = deployment()["items"][1]["spec"]
    assert policy["failurePolicy"] == "Fail"
    assert json.dumps(container["command"][2]) in policy["validations"][-1]["expression"]
