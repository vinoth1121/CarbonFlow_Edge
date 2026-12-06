"""Evaluate a per-profile median baseline on separately authorized pilot data."""
import argparse
import csv
import hashlib
import io
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from statistics import median


def evaluate(directory):
    quality = json.loads((directory / "feature-quality-report.json").read_text())
    if quality.get("training_authorized") is not True:
        return {"status": "training_disabled", "model_qualified": False}

    def rows(name):
        raw = (directory / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != quality["output_sha256"][name]:
            raise ValueError("Training input checksum mismatch")
        result = {}
        for row in csv.DictReader(io.StringIO(raw.decode())):
            key = row["run_id"]
            if not key or key in result:
                raise ValueError("Duplicate or missing run identity")
            result[key] = row
        return result

    features = rows("predictive-features.csv")
    targets = rows("energy-targets.csv")
    if features.keys() != targets.keys() or not features:
        raise ValueError("Feature and target runs must match")
    groups = defaultdict(list)
    for run, target in targets.items():
        if run == "60d09837-289b-4895-9a03-896c77b75f88":
            raise ValueError("Rejected F01 evidence")
        coverage = Decimal(target["coverage_percent"])
        energy = Decimal(target["observed_cpu_package_energy_joules"])
        if (not coverage.is_finite() or not 95 <= coverage <= 100 or not energy.is_finite()
                or energy <= 0 or target["energy_scope"] != "attributed_cpu_package"):
            raise ValueError("Ineligible measurement")
        row = features[run]
        group = tuple(row[k] for k in ("workload_profile", "benchmark_version",
                                       "planned_duration_seconds", "cpu_request_millicores",
                                       "cpu_limit_millicores", "memory_request_mib", "memory_limit_mib"))
        groups[group].append(energy)
    estimates = []
    for group, energies in sorted(groups.items()):
        if len(energies) < 2:
            raise ValueError("At least two independent runs per configuration are required")
        errors = [abs(actual - median(energies[:i] + energies[i+1:]))
                  for i, actual in enumerate(energies)]
        estimates.append({"configuration": group, "runs": len(energies),
                          "predicted_observed_joules": str(median(energies)),
                          "leave_one_run_out_mae_joules": str(sum(errors) / len(errors))})
    return {"status": "evaluated", "model_qualified": False, "estimates": estimates}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    print(json.dumps(evaluate(parser.parse_args().dataset), indent=2))
