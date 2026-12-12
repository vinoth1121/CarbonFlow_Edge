"""Evaluate paired end-to-end runs with full-interval energy and carbon evidence."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
from statistics import mean

DIGEST = re.compile(r"[0-9a-f]{64}")


def positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def measure(trace, duration):
    """Counter deltas must cover submission through completion with bounded gaps."""
    if not positive(duration) or not positive(trace["max_power_watts"]):
        raise ValueError("Invalid measurement duration or power ceiling")
    samples = trace["samples"]
    if len(samples) < 3 or samples[0][0] != 0 or samples[-1][0] != duration:
        raise ValueError("Energy trace must span the full Job lifecycle")
    if any(not all(type(value) in (int, float) and math.isfinite(value) and value >= 0 for value in pair)
           for pair in samples):
        raise ValueError("Invalid energy samples")
    for (start, first), (end, second) in zip(samples, samples[1:]):
        elapsed, delta = end - start, second - first
        if not 0 < elapsed <= 5 or not 0 <= delta <= elapsed * trace["max_power_watts"]:
            raise ValueError("Counter reset, implausible energy, or excessive sample gap")
    joules = samples[-1][1] - samples[0][1]
    if not positive(joules):
        raise ValueError("No positive energy recorded")
    return joules


def evaluate(runs):
    groups = defaultdict(dict)
    uids = set()
    pod_uids = set()
    for run in runs:
        if (
            run["device"] not in {"cpu", "cuda"} or run["job_uid"] in uids
            or run["pod_uid"] in pod_uids or not run["job_uid"] or not run["pod_uid"]
            or run["outputs_match"] is not True
        ):
            raise ValueError("Invalid matched run identity or output")
        uids.add(run["job_uid"])
        pod_uids.add(run["pod_uid"])
        pair = groups[run["pair"]]
        if run["device"] in pair:
            raise ValueError("Duplicate device in pair")
        pair[run["device"]] = run

    comparisons = []
    for pair_id, pair in groups.items():
        if set(pair) != {"cpu", "cuda"}:
            raise ValueError("Incomplete CPU/CUDA pair")
        cpu, gpu = pair["cpu"], pair["cuda"]
        if any(cpu[key] != gpu[key] for key in ("workload_signature", "output_reference", "node_uid", "image_digest", "sla_seconds")):
            raise ValueError("Unmatched workload, platform, output, or SLA")
        row = {"pair": pair_id, "devices": {}}
        for run in (cpu, gpu):
            duration, sla = run["end_to_end_seconds"], run["sla_seconds"]
            if not positive(duration) or not positive(sla):
                raise ValueError("Invalid SLA timing")
            row["devices"][run["device"]] = {
                "duration_seconds": duration, "sla_met": duration <= sla,
            }
        started = [run["submitted_at"] for run in (cpu, gpu)]
        if any(type(stamp) not in (int, float) or not math.isfinite(stamp) for stamp in started):
            raise ValueError("Invalid submission clock")
        first, second = sorted((cpu, gpu), key=lambda run: run["submitted_at"])
        if first["submitted_at"] + first["end_to_end_seconds"] > second["submitted_at"]:
            raise ValueError("Matched whole-system measurements must run sequentially")
        for run in (cpu, gpu):
            trace = run["energy"]
            if trace["scope"] != "whole_system" or not all(
                DIGEST.fullmatch(trace[key]) for key in ("trace_sha256", "calibration_sha256")
            ):
                raise ValueError("Matched energy requires documented whole-system metering")
            joules = measure(trace, run["end_to_end_seconds"])
            device = row["devices"][run["device"]]
            device["whole_system_joules"] = joules
            intensity = run.get("carbon")
            if intensity is not None:
                if (
                    not 0 <= intensity["grams_per_kwh"] <= 10000
                    or not DIGEST.fullmatch(intensity["source_sha256"])
                    or intensity["start"] > run["submitted_at"]
                    or intensity["end"] < run["submitted_at"] + run["end_to_end_seconds"]
                ):
                    raise ValueError("Carbon estimate lacks matching observation coverage")
                device["estimated_carbon_grams"] = joules / 3_600_000 * intensity["grams_per_kwh"]
        if any(cpu["energy"][key] != gpu["energy"][key] for key in ("meter_id", "calibration_sha256")):
            raise ValueError("Different meters or calibrations in pair")
        baseline, candidate = row["devices"]["cpu"], row["devices"]["cuda"]
        row["energy_reduction_percent"] = 100 * (1 - candidate["whole_system_joules"] / baseline["whole_system_joules"])
        if baseline.get("estimated_carbon_grams", 0) > 0 and "estimated_carbon_grams" in candidate:
            row["estimated_carbon_reduction_percent"] = 100 * (1 - candidate["estimated_carbon_grams"] / baseline["estimated_carbon_grams"])
        comparisons.append(row)
    if not comparisons:
        raise ValueError("No matched runs")
    return {
        "pairs": comparisons,
        "mean_paired_energy_reduction_percent": mean(row["energy_reduction_percent"] for row in comparisons),
        "all_slas_met": all(device["sla_met"] for row in comparisons for device in row["devices"].values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", type=Path)
    args = parser.parse_args()
    print(json.dumps(evaluate(json.loads(args.measurements.read_bytes())), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
