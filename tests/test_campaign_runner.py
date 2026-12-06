import pytest

from tools import campaign_runner as runner


@pytest.mark.parametrize(
    "number,cpu",
    [(1, "1"), (2, "250m"), (3, "500m")],
)
def test_campaign_profile_mapping(number, cpu):

    runner.configure_profile(number)

    assert runner.EXPECTED_RESOURCES["limits"]["cpu"] == cpu

    assert runner.EXPECTED_RESOURCES["requests"]["cpu"] == "250m"


@pytest.mark.parametrize("number", [0, 16, 100])
def test_invalid_campaign_slot(number):

    with pytest.raises(ValueError):
        runner.campaign_slot(number)


def test_first_campaign_database_checkpoint():

    assert runner.expected_counts(1) == {
        "workloads": 24,
        "workload_runs": 21,
        "workload_energy_measurements": 8,
        "scheduling_decisions": 3,
    }


def test_second_campaign_database_checkpoint():

    assert runner.expected_counts(2) == {
        "workloads": 25,
        "workload_runs": 22,
        "workload_energy_measurements": 9,
        "scheduling_decisions": 3,
    }


def test_campaign_directory_isolation():

    assert runner.output_directory(1).as_posix() == (
        "evidence/campaign-v1/runs/C01"
    )


def test_execution_disabled():

    assert runner.EXECUTE is False
