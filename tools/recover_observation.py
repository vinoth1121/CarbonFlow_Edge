"""Recalculate a completed attempt from archived Pod identity and a Prometheus export."""
import argparse
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID

from backend.app.services.energy_attribution import calculate_pod_energy


def recover(attempt, export):
    def load(name):
        return json.loads((attempt / name).read_text())

    execution = load("execution-evidence.json")
    run = load("run-latest.json")
    pod = load("kubernetes-pod.json")["metadata"]
    job = load("kubernetes-job.json")["metadata"]
    if (run["status"] != "succeeded" or run["run_id"] != execution["run_id"]
            or pod["uid"] != execution["pod_uid"] or job["uid"] != execution["job_uid"]
            or pod["namespace"] != "carbonflow-jobs"
            or not any(ref.get("kind") == "Job" and ref.get("uid") == job["uid"]
                       and ref.get("controller") is True for ref in pod["ownerReferences"])):
        raise ValueError("Archived attempt identity mismatch")
    raw = json.loads(export.read_text())
    if raw["status"] != "success" or raw["data"]["resultType"] != "matrix":
        raise ValueError("Expected a successful range-vector result")
    series, = raw["data"]["result"]
    expected = {"__name__": "kepler_pod_cpu_joules_total", "zone": "package",
                "job": "kepler", "namespace": "kepler", "pod_namespace": pod["namespace"],
                "pod_name": pod["name"], "pod_id": str(UUID(pod["uid"])),
                "node_name": execution["node"]}
    if any(series["metric"].get(k) != v for k, v in expected.items()):
        raise ValueError("Energy series identity mismatch")
    start, end = (datetime.fromisoformat(execution[k]) for k in ("started_at", "finished_at"))
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("Execution timestamps require a timezone")
    report = calculate_pod_energy(series["values"], start.timestamp(), end.timestamp())
    return {"run_id": run["run_id"], "measurement": report, "persisted": False,
            "execution_authorized": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    print(json.dumps(recover(args.attempt, args.export), indent=2))
