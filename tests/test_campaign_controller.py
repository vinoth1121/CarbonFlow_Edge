import pytest

from tools.campaign_plan import build_plan

from tools.campaign_controller import (
    FEATURES,
    validate_energy,
    validate_features,
    next_experiment,
    verify_manifest,
)


def valid_energy():

    return {
        "observed_duration_seconds": 118,
        "execution_duration_seconds": 120,
        "largest_sample_gap_seconds": 2,
        "observed_energy_joules": 177.713694,
        "observed_average_power_watts": 1.506048,
        "sample_count": 60,
        "counter_resets": 0,
        "extrapolated": False,
        "energy_scope": "attributed_cpu_package",
    }


def valid_features():

    return {
        name: {
            "window_start": 0,
            "window_end": 180,
            "prometheus_response": {
                "status": "success",
                "data": {
                    "resultType": "matrix",
                    "result": [{
                        "values": [
                            [30, "1"],
                            [60, "2"],
                            [90, "3"],
                        ],
                    }],
                },
            },
        }
        for name in FEATURES
    }


def test_accept_valid_energy():

    assert validate_energy(valid_energy())


@pytest.mark.parametrize("field,value", [
    ("observed_duration_seconds", 110),
    ("largest_sample_gap_seconds", 4),
    ("counter_resets", 1),
    ("extrapolated", True),
    ("observed_energy_joules", 0),
    ("observed_energy_joules", "NaN"),
    ("sample_count", 2),
    ("energy_scope", "whole_device"),
    ("execution_duration_seconds", 90),
])
def test_reject_invalid_energy(field, value):

    data = valid_energy()
    data[field] = value

    with pytest.raises(ValueError):
        validate_energy(data)


def test_accept_valid_features():

    summary = validate_features(valid_features())

    assert len(summary) == 4

    assert all(
        item["minimum_samples"] == 3
        for item in summary.values()
    )


def test_reject_missing_feature():

    data = valid_features()
    data.pop("node_load1")

    with pytest.raises(ValueError):
        validate_features(data)


def test_reject_insufficient_samples():

    data = valid_features()

    data["node_load1"]["prometheus_response"][
        "data"
    ]["result"][0]["values"] = [[30, "1"]]

    with pytest.raises(ValueError):
        validate_features(data)


def test_reject_duplicate_timestamp():

    data = valid_features()

    data["node_load1"]["prometheus_response"][
        "data"
    ]["result"][0]["values"] = [
        [30, "1"],
        [30, "2"],
        [90, "3"],
    ]

    with pytest.raises(ValueError):
        validate_features(data)


def test_first_experiment(tmp_path):

    slot = next_experiment(
        build_plan(),
        tmp_path / "runs",
    )

    assert slot["experiment_id"] == "C01"
    assert slot["cpu_limit_millicores"] == 1000


def test_reject_out_of_order_experiment(tmp_path):

    root = tmp_path / "runs"

    (root / "C02").mkdir(parents=True)

    with pytest.raises(
        ValueError,
        match="sequence violation",
    ):

        next_experiment(build_plan(), root)


def test_reject_incomplete_previous_attempt(tmp_path):

    root = tmp_path / "runs"

    (root / "C01").mkdir(parents=True)

    with pytest.raises(
        ValueError,
        match="Missing checksum manifest",
    ):

        next_experiment(build_plan(), root)


def test_reject_duplicate_manifest_entries(tmp_path):

    (tmp_path / "SHA256SUMS").write_text(
        ("0" * 64 + "  benchmark.log\n") * 2
    )

    with pytest.raises(ValueError):
        verify_manifest(tmp_path)


def test_reject_unplanned_experiment(tmp_path):

    root = tmp_path / "runs"

    (root / "C16").mkdir(parents=True)

    with pytest.raises(ValueError):
        next_experiment(build_plan(), root)
