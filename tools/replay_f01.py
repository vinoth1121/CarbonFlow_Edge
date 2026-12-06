"""Reproduce the archived F01 measurement without cluster or database access."""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from backend.app.services.energy_attribution import calculate_pod_energy


def replay(directory):
    manifest = dict(
        reversed(line.split("  ", 1))
        for line in (directory / "SHA256SUMS").read_text().splitlines()
    )

    def record(name):
        raw = (directory / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != manifest[name]:
            raise ValueError(f"Evidence checksum mismatch for {name}")
        return json.loads(raw)

    execution = record("execution-evidence.json")
    decision = record("rejection-result.json")
    raw = record("recovery-raw-energy.json")
    series, = raw["data"]["result"]
    if not (series["metric"]["pod_id"] == execution["pod_uid"] == decision["pod_uid"]
            and execution["run_id"] == decision["run_id"]):
        raise ValueError("Archived execution identities differ")
    report = calculate_pod_energy(
        series["values"],
        datetime.fromisoformat(execution["started_at"]).timestamp(),
        datetime.fromisoformat(execution["finished_at"]).timestamp(),
    )
    if report != record("recovery-energy-recalculation.json"):
        raise ValueError("Recalculated telemetry differs from the archived result")
    return report


if __name__ == "__main__":
    print(json.dumps(replay(Path(__file__).resolve().parents[1] / "evidence/F01"), indent=2))
