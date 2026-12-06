"""Inspect the F01/F02 experiment sequence without registering or retrying a Job."""
import argparse
import json
from pathlib import Path


def inspect(root, experiment):
    original = root / f"v2-feasibility-{experiment}-5s"
    recovery = root / f"v2-feasibility-{experiment}-recovery"
    result = {"experiment": experiment, "execution_authorized": False}
    if not root.is_dir():
        raise ValueError("Experiment archive is unavailable")
    if (recovery / "rejection-result.json").is_file():
        record = json.loads((recovery / "rejection-result.json").read_text())
        execution = json.loads((original / "execution-evidence.json").read_text())
        if (record["experiment_id"] != experiment or record["pilot_accepted"] is not False
                or record["run_id"] != execution["run_id"] or record["pod_uid"] != execution["pod_uid"]):
            raise ValueError("Conflicting experiment evidence")
        return dict(result, status="rejected", run_id=record["run_id"],
                    coverage_percent=record["actual_coverage_percent"])
    if (original / "pilot-quality.json").is_file():
        quality = json.loads((original / "pilot-quality.json").read_text())
        execution = json.loads((original / "execution-evidence.json").read_text())
        if quality["run_id"] != execution["run_id"] or type(quality["pilot_accepted"]) is not bool:
            raise ValueError("Conflicting experiment quality record")
        return dict(result, status="accepted" if quality["pilot_accepted"] else "rejected",
                    run_id=quality["run_id"])
    if original.exists() or recovery.exists():
        return dict(result, status="inspect_existing_attempt")
    return dict(result, status="no_archived_attempt")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps([inspect(args.archive, name) for name in ("F01", "F02")], indent=2))
