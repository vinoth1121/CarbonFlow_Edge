"""Unit tests for the research energy advisory service."""

import pytest

from tools import campaign_advisory as advisory


MODEL = {
    "type": "profile_median",
    "median_energy_joules": {
        "250": 16.530732,
        "500": 45.309821,
        "1000": 139.149480,
    },
}


@pytest.mark.parametrize(
    "cpu,expected",
    [
        (250, 16.530732),
        (500, 45.309821),
        (1000, 139.149480),
    ],
)
def test_supported_profiles(cpu, expected):

    assert advisory.predict_energy(
        MODEL, cpu
    ) == expected


@pytest.mark.parametrize(
    "cpu",
    [0, 750, 2000, -250, True],
)
def test_unsupported_profiles(cpu):

    with pytest.raises(ValueError):

        advisory.predict_energy(MODEL, cpu)


@pytest.mark.parametrize(
    "field,value",
    [
        ("cpu_request_millicores", 500),
        ("memory_limit_mib", 256),
        ("duration_seconds", 240),
    ],
)
def test_unsupported_configuration(field, value):

    with pytest.raises(ValueError):

        advisory.predict_energy(
            MODEL,
            250,
            **{field: value},
        )


def test_carbon_unit_conversion():

    result = advisory.estimate_carbon(
        3_600_000,
        500,
    )

    assert result == pytest.approx(500)


def test_zero_carbon_intensity():

    assert advisory.estimate_carbon(
        100, 0
    ) == 0


@pytest.mark.parametrize(
    "energy,intensity",
    [
        (-1, 500),
        (100, -1),
        (float("nan"), 500),
        (100, float("inf")),
    ],
)
def test_invalid_carbon_values(energy, intensity):

    with pytest.raises(ValueError):

        advisory.estimate_carbon(
            energy, intensity
        )


def test_advisory_does_not_authorize_execution():

    artifact = {
        "model": MODEL,
        "selected_model": "profile_median",
    }

    evaluation = {
        "profile_metrics": {
            "250": {
                "mae_joules": 0.82776,
                "mape_percent": 5.3534,
                "observations": 2,
            }
        }
    }

    result = advisory.build_advice(
        artifact,
        evaluation,
        250,
        675,
    )

    assert result["execution_authorized"] is False
    assert result["production_qualified"] is False
    assert result["carbon_is_live_measurement"] is False
    assert result["confidence_interval_available"] is False
