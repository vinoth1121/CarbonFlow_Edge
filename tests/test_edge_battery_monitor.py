import pytest

from tools.edge_battery_monitor import (
    decision,
    valid_soc,
)


def samples(soc, ac=False,
            status="Discharging"):

    return [
        (
            timestamp,
            {
                "source": "linux_sysfs",
                "soc_percent": soc,
                "ac_online": ac,
                "batteries": [{
                    "status": status,
                }],
            },
        )
        for timestamp in (100, 102, 104)
    ]


@pytest.mark.parametrize(
    "soc,expected",
    [
        (0, "suspend"),
        (25, "suspend"),
        (29, "suspend"),
        (29.9, "suspend"),
        (30, "hold"),
        (35, "hold"),
        (39, "hold"),
        (39.9, "hold"),
        (40, "resume"),
        (75, "resume"),
        (100, "resume"),
    ],
)
def test_thresholds(soc, expected):

    assert decision(
        samples(soc), 104
    ) == expected


@pytest.mark.parametrize(
    "value",
    [
        None, True, False,
        -1, 101,
        float("nan"),
        float("inf"),
        "29",
    ],
)
def test_invalid_telemetry(value):

    assert not valid_soc(value)

    assert decision(
        samples(value), 104
    ) == "hold"


def test_ac_connected():

    assert decision(
        samples(20, ac=True), 104
    ) == "hold"


def test_unknown_ac():

    assert decision(
        samples(20, ac=None), 104
    ) == "hold"


def test_not_discharging():

    assert decision(
        samples(20, status="Unknown"), 104
    ) == "hold"


def test_stale_samples():

    assert decision(
        samples(20), 150
    ) == "hold"


def test_incomplete_samples():

    assert decision(
        samples(20)[:2], 104
    ) == "hold"


def test_transient_low_battery():

    readings = samples(25)

    readings[-1][1]["soc_percent"] = 31

    assert decision(
        readings, 104
    ) == "hold"


def test_nonphysical_source():

    readings = samples(25)

    readings[0][1]["source"] = "synthetic"

    assert decision(
        readings, 104
    ) == "hold"


def test_missing_battery():

    readings = samples(25)

    readings[0][1]["batteries"] = []

    assert decision(
        readings, 104
    ) == "hold"
