from pathlib import Path

from tools.replay_f01 import replay


def test_verified_archived_samples_reproduce_f01():
    report = replay(Path(__file__).resolve().parents[1] / "evidence/F01")
    assert report["sample_count"] == 23
    assert report["coverage_percent"] == 91.67
    assert report["observed_energy_joules"] == 17.01652
    assert report["extrapolated"] is False
