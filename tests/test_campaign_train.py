"""Tests for development-only ML model selection."""

import json

import numpy as np
import pytest

from tools import campaign_train as ml


@pytest.fixture
def dataset():

    x = np.asarray([
        [
            cpu,
            250,
            128,
            120,
            1800 + block * 50,
            5 + block,
            0.5 + block * 0.1,
            10000 - block * 100,
        ]
        for block in range(3)
        for cpu in ml.PROFILES
    ], dtype=float)

    y = x[:, 0] * 0.15 + 2

    groups = np.repeat(
        ["B1", "B2", "B3"],
        3,
    )

    ids = [
        f"C{i:02d}"
        for i in range(1, 10)
    ]

    return x, y, groups, ids


def test_valid_development_data(dataset):

    x, y, groups, _ = dataset

    ml.validate_arrays(x, y, groups)


def test_invalid_target_rejected(dataset):

    x, y, groups, _ = dataset

    y[0] = -1

    with pytest.raises(ValueError):

        ml.validate_arrays(x, y, groups)


def test_invalid_block_rejected(dataset):

    x, y, groups, _ = dataset

    groups[0] = "B4"

    with pytest.raises(ValueError):

        ml.validate_arrays(x, y, groups)


@pytest.mark.parametrize(
    "name",
    ml.CANDIDATES,
)
def test_model_roundtrip(dataset, name):

    x, y, _, _ = dataset

    model = ml.fit_model(name, x, y)

    restored = json.loads(
        json.dumps(model)
    )

    original = ml.predict(model, x)

    reconstructed = ml.predict(restored, x)

    np.testing.assert_allclose(
        original,
        reconstructed,
    )

    assert np.isfinite(original).all()
    assert np.all(original >= 0)


def test_grouped_cross_validation(dataset):

    x, y, groups, ids = dataset

    results = ml.cross_validate(
        x, y, groups, ids
    )

    for candidate in results.values():

        assert len(candidate["folds"]) == 3

        assert len(
            candidate["out_of_fold_predictions"]
        ) == 9

        seen = set()

        for fold in candidate["folds"]:

            train = set(fold["training_ids"])

            test = set(fold["validation_ids"])

            assert len(train) == 6
            assert len(test) == 3
            assert not train.intersection(test)
            assert not seen.intersection(test)

            seen.update(test)

        assert seen == set(ids)


def test_baseline_wins_exact_tie():

    results = {
        name: {
            "metrics": {
                "mae_joules": 2.0,
            },
        }
        for name in ml.CANDIDATES
    }

    assert ml.select_model(results) == (
        "profile_median"
    )


def test_perfect_prediction_metrics():

    y = np.asarray([10.0, 20.0, 30.0])

    result = ml.metrics(y, y)

    assert result["mae_joules"] == 0
    assert result["rmse_joules"] == 0
    assert result["mape_percent"] == 0


def test_unknown_profile_rejected(dataset):

    x, y, _, _ = dataset

    model = ml.fit_model(
        "profile_median",
        x,
        y,
    )

    invalid = x.copy()

    invalid[0, 0] = 750

    with pytest.raises(ValueError):

        ml.predict(model, invalid)
