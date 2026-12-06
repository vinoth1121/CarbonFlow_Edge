import hashlib
import json
from pathlib import Path
import shutil

import pytest

from tools import feasibility_runner as runner


@pytest.fixture
def closed_f01(tmp_path):
    original = tmp_path / "v2-feasibility-F01-5s"
    recovered = tmp_path / "v2-feasibility-F01-recovery"
    original.mkdir()
    recovered.mkdir()
    packaged = Path(__file__).resolve().parents[1] / "evidence/F01"
    for name in ("execution-evidence.json", "rejection-result.json",
                 "recovery-energy-recalculation.json", "recovery-raw-energy.json"):
        shutil.copyfile(packaged / name, recovered / name)
    shutil.copyfile(packaged / "execution-evidence.json", original / "execution-evidence.json")
    (original / "experiment-failure.json").write_text("{}")
    (original / "preflight.json").write_text('{"runtime_identity":"test-runtime"}')
    shutil.copyfile(original / "preflight.json", recovered / "preflight.json")
    (recovered / "original-evidence-sha256.json").write_text(json.dumps({
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in original.iterdir()}))
    runner.write_evidence_manifest(recovered)
    return original, recovered


def test_documented_rejection_closes_sequence_without_measurement(closed_f01):
    original, _ = closed_f01
    counts = runner.verified_rejected_f01(original, "test-runtime")
    assert counts["workload_energy_measurements"] == runner.EXPECTED_INITIAL_COUNTS["workload_energy_measurements"]
    assert counts["workload_runs"] == runner.EXPECTED_INITIAL_COUNTS["workload_runs"] + 1


def test_original_tampering_blocks_preflight(closed_f01):
    original, _ = closed_f01
    (original / "experiment-failure.json").write_text('{"changed":true}')
    with pytest.raises(ValueError, match="checksum"):
        runner.verified_rejected_f01(original, "test-runtime")


@pytest.mark.parametrize("field,value", [("pilot_accepted", True), ("measurement_persisted", True),
                                          ("actual_coverage_percent", "96"), ("run_id", "wrong")])
def test_reclassified_or_unrelated_prior_attempt_blocks(closed_f01, field, value):
    original, recovered = closed_f01
    path = recovered / "rejection-result.json"
    record = json.loads(path.read_text())
    record[field] = value
    path.write_text(json.dumps(record))
    runner.write_evidence_manifest(recovered)
    with pytest.raises(ValueError):
        runner.verified_rejected_f01(original, "test-runtime")


@pytest.mark.parametrize("suffix", ["5s", "2s", "recovery"])
def test_existing_f02_blocks_any_new_attempt(tmp_path, suffix):
    runner.prevent_duplicate_attempt(tmp_path, 2)
    (tmp_path / f"v2-feasibility-F02-{suffix}").mkdir()
    with pytest.raises(ValueError, match="Existing experiment"):
        runner.prevent_duplicate_attempt(tmp_path, 2)
