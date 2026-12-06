"""Offline tests for independent evaluation."""

import numpy as np
import pytest

from tools import campaign_evaluate as ev


@pytest.fixture
def dataset():

    x = np.asarray([
        [cpu, 250, 128, 120, 1100, 3, 0.5, 8500]
        for _ in range(2)
        for cpu in (250, 500, 1000)
    ], dtype=float)

    y = np.asarray([
        20, 45, 150,
        20, 45, 150,
    ], dtype=float)

    groups = np.repeat(["4", "5"], 3)

    model = {
        "type": "profile_median",
        "median_energy_joules": {
            "250": 20.0,
            "500": 45.0,
            "1000": 150.0,
        },
    }

    return model, x, y, groups


def test_perfect_evaluation(dataset):

    model, x, y, groups = dataset

    result = ev.evaluate(model, x, y, groups)

    assert result["overall_metrics"]["mae_joules"] == 0
    assert len(result["predictions"]) == 6
    assert len(result["profile_metrics"]) == 3


def test_invalid_target(dataset):

    model, x, y, groups = dataset

    y[0] = -1

    with pytest.raises(ValueError):

        ev.evaluate(model, x, y, groups)


def test_incomplete_block(dataset):

    model, x, y, groups = dataset

    groups[0] = "5"

    with pytest.raises(ValueError):

        ev.evaluate(model, x, y, groups)


def test_configuration_mismatch(dataset):

    model, x, y, groups = dataset

    x[0, 3] = 240

    with pytest.raises(ValueError):

        ev.evaluate(model, x, y, groups)


def test_nonfinite_telemetry(dataset):

    model, x, y, groups = dataset

    x[0, 4] = np.nan

    with pytest.raises(ValueError):

        ev.evaluate(model, x, y, groups)


def test_model_not_mutated(dataset):

    import copy

    model, x, y, groups = dataset

    before = copy.deepcopy(model)

    ev.evaluate(model, x, y, groups)

    assert model == before
