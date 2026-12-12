"""Publish a private, fresh placement snapshot using a read-only kubeconfig."""
import argparse
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from backend.app.services.scheduler_research import STATE


def collect(kubeconfig, resource, *args):
    output = subprocess.run(
        ["kubectl", "--kubeconfig", str(kubeconfig), "--request-timeout=8s",
         "get", resource, *args, "-o", "json"],
        capture_output=True, timeout=12, check=True,
    )
    return json.loads(output.stdout)["items"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kubeconfig", type=Path)
    parser.add_argument("--output", type=Path, default=STATE / "measured-inventory.json")
    args = parser.parse_args()
    started = time.time()
    nodes = collect(args.kubeconfig, "nodes")
    pods = collect(args.kubeconfig, "pods", "--all-namespaces")
    snapshot = {
        "collected_at": started,
        "nodes": [
            {
                "metadata": {key: node["metadata"][key] for key in
                             ("name", "uid", "labels", "deletionTimestamp") if key in node["metadata"]},
                "spec": {key: node["spec"][key] for key in ("taints", "unschedulable") if key in node["spec"]},
                "status": {key: node["status"][key] for key in ("allocatable", "conditions", "images")},
            }
            for node in nodes
        ],
        "pods": [
            {
                "spec": {
                    **{key: pod["spec"][key] for key in ("nodeName", "overhead", "resources") if key in pod["spec"]},
                    **{key: [{"resources": c.get("resources", {})} for c in pod["spec"].get(key, [])]
                       for key in ("containers", "initContainers")},
                },
                "status": {"phase": pod["status"].get("phase")},
            }
            for pod in pods
        ],
    }
    destination = args.output
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=destination.parent, delete=False) as output:
        try:
            json.dump(snapshot, output)
            output.flush()
            os.fsync(output.fileno())
            os.replace(output.name, destination)
        finally:
            Path(output.name).unlink(missing_ok=True)
    print(f"Published placement inventory for {len(nodes)} node(s) and {len(pods)} pod(s)")


if __name__ == "__main__":
    main()
