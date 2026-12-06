
"""Tests for workload energy attribution."""

import pytest

from backend.app.services.energy_attribution import (
    calculate_pod_energy,
)


START = 1000
END = 1120

SAMPLES = [
    (1004, "1.007178"),
    (1019, "5.553597"),
    (1034, "9.525213"),
    (1049, "13.544129"),
    (1064, "16.856568"),
    (1079, "20.513596"),
    (1094, "24.474922"),
    (1109, "28.328239"),
]


def test_valid_benchmark():
    result = calculate_pod_energy(
        SAMPLES, START, END
    )

    assert result["sample_count"] == 8
    assert result["coverage_percent"] == 87.5

    assert (
        result["observed_energy_joules"]
        == pytest.approx(27.321061)
    )

    assert result["extrapolated"] is False
    assert result["counter_resets"] == 0


def test_insufficient_samples():
    with pytest.raises(ValueError):
        calculate_pod_energy(
            SAMPLES[:2], START, END
        )


def test_insufficient_coverage():
    with pytest.raises(ValueError):
        calculate_pod_energy(
            SAMPLES[:5], START, END
        )


def test_counter_reset():
    samples = SAMPLES.copy()
    samples[4] = (1064, "0.5")

    with pytest.raises(ValueError):
        calculate_pod_energy(
            samples, START, END
        )


def test_excessive_sample_gap():
    samples = SAMPLES[:2] + SAMPLES[4:]

    with pytest.raises(ValueError):
        calculate_pod_energy(
            samples, START, END
        )


def test_duplicate_timestamp():
    samples = SAMPLES.copy()
    samples.insert(2, samples[1])

    with pytest.raises(ValueError):
        calculate_pod_energy(
            samples, START, END
        )


@pytest.mark.parametrize(
    "value",
    ["NaN", "Inf", "-1"],
)
def test_invalid_counter(value):
    samples = SAMPLES.copy()
    samples[3] = (1049, value)

    with pytest.raises(ValueError):
        calculate_pod_energy(
            samples, START, END
        )


def test_invalid_execution_duration():
    with pytest.raises(ValueError):
        calculate_pod_energy(
            SAMPLES, END, START
        )
