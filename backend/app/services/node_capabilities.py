"""Discover advertised heterogeneous capacity from the scoped cluster snapshot."""
import os
import re

from backend.app.services.scheduler_placement import inventory, active, quantity

DEVICE = "nvidia.com/gpu"
ARCHITECTURES = {"amd64": "x86_64", "arm64": "arm64"}


def configured_npu_resources():
    names = frozenset(filter(None, os.environ.get("CARBONFLOW_NPU_RESOURCES", "").split(",")))
    if any(not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}/[a-z0-9][a-z0-9._-]{0,62}", name)
           or name == DEVICE for name in names):
        raise ValueError("Invalid NPU extended resource name")
    return names


def discover(snapshot, now, *, npu_resources=frozenset()):
    if not 0 <= now.timestamp() - snapshot["collected_at"] <= 120:
        raise ValueError("Kubernetes inventory expired")
    nodes = {node["metadata"]["name"]: node for node in snapshot["nodes"]}
    result = []
    for entry in inventory(snapshot["nodes"], snapshot["pods"]):
        raw = nodes[entry["node"]]
        architecture = ARCHITECTURES.get(entry["labels"].get("kubernetes.io/arch"))
        assigned = [
            pod["spec"] for pod in snapshot["pods"]
            if active(pod) and pod["spec"].get("nodeName") == entry["node"]
        ]
        extended = {}
        for key in sorted({DEVICE} | set(npu_resources)):
            alloc = quantity(raw["status"].get("allocatable", {}).get(key, 0))
            used = sum(
                quantity(container.get("resources", {}).get("requests", {}).get(key, 0))
                for spec in assigned for container in spec.get("containers", []) + spec.get("initContainers", [])
            )
            if alloc > 0:
                extended[key] = max(0, int(alloc - used))
        result.append({
            "name": entry["node"], "uid": raw["metadata"].get("uid"), "architecture": architecture,
            "placement_eligible": entry["eligible_basic"] and bool(architecture) and bool(raw["metadata"].get("uid")),
            "reasons": entry["reasons"], "free_millicores": int(entry.get("free", {}).get("cpu", 0) * 1000),
            "free_memory_bytes": int(entry.get("free", {}).get("memory", 0)),
            "free_pod_slots": int(entry.get("free", {}).get("pods", 0)), "extended_resources": extended,
        })
    return result
