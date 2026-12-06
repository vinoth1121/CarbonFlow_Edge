import csv
import hashlib
import json
import pytest
from tools.energy_prediction import evaluate
from tools.experiment_status import inspect


def test_interrupted_attempt_is_inspection_only(tmp_path):
    assert inspect(tmp_path, "F02")["status"] == "no_archived_attempt"
    (tmp_path / "v2-feasibility-F02-5s").mkdir()
    result = inspect(tmp_path, "F02")
    assert result["status"] == "inspect_existing_attempt"
    assert result["execution_authorized"] is False


def test_model_permission_precedes_data_access(tmp_path):
    (tmp_path / "feature-quality-report.json").write_text('{"training_authorized":false}')
    assert evaluate(tmp_path)["status"] == "training_disabled"


def test_held_out_estimates_and_integrity(tmp_path):
    hashes = {}
    features = dict(workload_profile="test", benchmark_version="v2", planned_duration_seconds=120,
                    cpu_request_millicores=250, cpu_limit_millicores=500,
                    memory_request_mib=64, memory_limit_mib=128)
    for name, rows in [
        ("predictive-features.csv", [dict(run_id=str(i), **features) for i in range(3)]),
        ("energy-targets.csv", [dict(run_id=str(i), observed_cpu_package_energy_joules=e,
                                     coverage_percent=100, energy_scope="attributed_cpu_package")
                                for i, e in enumerate([10, 20, 30])]),
    ]:
        path = tmp_path / name
        with path.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(rows)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    (tmp_path / "feature-quality-report.json").write_text(json.dumps(
        {"training_authorized": True, "output_sha256": hashes}))
    estimate, = evaluate(tmp_path)["estimates"]
    assert estimate["predicted_observed_joules"] == "20"
    assert estimate["leave_one_run_out_mae_joules"] == "10"
    (tmp_path / "energy-targets.csv").write_text("corrupted")
    with pytest.raises(ValueError, match="checksum"):
        evaluate(tmp_path)
