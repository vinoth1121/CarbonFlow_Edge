import hashlib

from collections import Counter

import pytest

from tools.campaign_plan import (
    build_plan,
    serialize,
    write_plan,
)


def test_campaign_size():

    plan = build_plan()

    assert len(plan["experiments"]) == 15

    assert plan["experiment_count"] == 15


def test_balanced_profiles():

    experiments = build_plan()["experiments"]

    counts = Counter(
        item["cpu_limit_millicores"]
        for item in experiments
    )

    assert counts == {
        250: 5,
        500: 5,
        1000: 5,
    }


@pytest.mark.parametrize("block", range(1, 6))
def test_each_block_contains_every_profile(block):

    experiments = build_plan()["experiments"]

    profiles = sorted(
        item["cpu_limit_millicores"]
        for item in experiments
        if item["block"] == block
    )

    assert profiles == [250, 500, 1000]


def test_reproducible_randomization():

    assert serialize(build_plan()) == serialize(
        build_plan()
    )


def test_unique_experiment_identity():

    experiments = build_plan()["experiments"]

    identities = {
        item["experiment_id"]
        for item in experiments
    }

    assert len(identities) == 15

    assert [
        item["sequence"] for item in experiments
    ] == list(range(1, 16))


def test_dataset_partition():

    experiments = build_plan()["experiments"]

    counts = Counter(
        item["dataset_partition"]
        for item in experiments
    )

    assert counts == {
        "development": 9,
        "held_out": 6,
    }


def test_scientific_acceptance_policy():

    policy = build_plan()["acceptance"]

    assert policy["minimum_coverage_percent"] == 95

    assert policy["maximum_energy_sample_gap_seconds"] == 3

    assert policy["counter_resets_allowed"] == 0

    assert policy["extrapolation_allowed"] is False

    assert policy["checksum_verification_required"] is True


def test_execution_disabled():

    plan = build_plan()

    assert plan["safety"]["execution_authorized"] is False

    assert plan["safety"]["automatic_retries_allowed"] is False

    assert plan["dataset_policy"]["training_authorized"] is False

    assert plan["dataset_policy"]["model_qualified"] is False


def test_plan_integrity(tmp_path):

    destination = tmp_path / "plan.json"

    plan = build_plan()

    digest = write_plan(destination, plan)

    assert digest == hashlib.sha256(
        destination.read_bytes()
    ).hexdigest()


def test_identical_plan_can_be_verified(tmp_path):

    destination = tmp_path / "plan.json"

    plan = build_plan()

    first = write_plan(destination, plan)

    second = write_plan(destination, plan)

    assert first == second


def test_existing_plan_cannot_be_overwritten(tmp_path):

    destination = tmp_path / "plan.json"

    original = build_plan()

    write_plan(destination, original)

    modified = build_plan()

    modified["campaign_id"] = "different-campaign"

    with pytest.raises(
        RuntimeError,
        match="Refusing to overwrite",
    ):

        write_plan(destination, modified)

    assert destination.read_bytes() == serialize(
        original
    )
