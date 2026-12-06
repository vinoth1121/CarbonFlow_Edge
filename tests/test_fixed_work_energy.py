"""Independent fixed-work energy quality tests."""

import pytest

from tools import fixed_work_energy as energy


@pytest.fixture
def fixture():

    identity = {
        "pod_uid": "test-pod-uid",
        "pod_name": "test-benchmark-pod",
        "node": "test-node",
    }

    raw = {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [{
                "metric": {
                    "__name__":
                        energy.METRIC,
                    "zone": "package",
                    "namespace": "kepler",
                    "job": "kepler",
                    "pod_namespace":
                        "carbonflow-jobs",
                    "pod_id":
                        identity["pod_uid"],
                    "pod_name":
                        identity["pod_name"],
                    "node_name":
                        identity["node"],
                },
                "values": [
                    [100 + i * 2, str(10 + i)]
                    for i in range(11)
                ],
            }],
        },
    }

    return raw, identity


def test_valid_energy_series(fixture):

    raw, identity = fixture

    _, result = energy.validate_series(
        raw, identity, 100, 120
    )

    assert result["sample_count"] == 11
    assert result["unrounded_coverage_percent"] == 100
    assert result["largest_sample_gap_seconds"] == 2


@pytest.mark.parametrize(
    "label",
    [
        "__name__",
        "zone",
        "namespace",
        "job",
        "pod_namespace",
        "pod_id",
        "pod_name",
        "node_name",
    ],
)
def test_identity_mismatch_rejected(fixture, label):

    raw, identity = fixture

    raw["data"]["result"][0]["metric"][label] = "wrong"

    with pytest.raises(ValueError):

        energy.validate_series(
            raw, identity, 100, 120
        )


def test_duplicate_series_rejected(fixture):

    raw, identity = fixture

    raw["data"]["result"].append(
        raw["data"]["result"][0]
    )

    with pytest.raises(ValueError):

        energy.validate_series(
            raw, identity, 100, 120
        )


def test_low_coverage_rejected(fixture):

    raw, identity = fixture

    raw["data"]["result"][0]["values"].pop()

    with pytest.raises(ValueError, match="coverage"):

        energy.validate_series(
            raw, identity, 100, 120
        )


def test_large_gap_rejected(fixture):

    raw, identity = fixture

    del raw["data"]["result"][0]["values"][5]

    with pytest.raises(ValueError, match="gap"):

        energy.validate_series(
            raw, identity, 100, 120
        )


def test_counter_reset_rejected(fixture):

    raw, identity = fixture

    raw["data"]["result"][0]["values"][5][1] = "1"

    with pytest.raises(ValueError, match="reset"):

        energy.validate_series(
            raw, identity, 100, 120
        )


def test_nonfinite_counter_rejected(fixture):

    raw, identity = fixture

    raw["data"]["result"][0]["values"][5][1] = "NaN"

    with pytest.raises(ValueError):

        energy.validate_series(
            raw, identity, 100, 120
        )


def test_duplicate_timestamp_rejected(fixture):

    raw, identity = fixture

    values = raw["data"]["result"][0]["values"]

    values[5][0] = values[4][0]

    with pytest.raises(ValueError, match="timestamps"):

        energy.validate_series(
            raw, identity, 100, 120
        )


def test_empty_series_rejected(fixture):

    raw, identity = fixture

    raw["data"]["result"] = []

    with pytest.raises(ValueError):

        energy.validate_series(
            raw, identity, 100, 120
        )
