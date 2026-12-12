import pytest

from backend.app.services.which_final import (
    advise, CPU, GPU, SIGNATURE,
)


@pytest.mark.parametrize(
    "gpu,cpu,deadline,expected",
    [
        (True, True, 30, GPU),
        (False, True, 30, CPU),
        (True, False, 30, GPU),
        (False, False, 30, None),
        (True, True, 3, GPU),
        (True, True, 1, None),
        (False, True, 10, None),
    ],
)
def test_selection(gpu, cpu, deadline, expected):

    result = advise(
        deadline_seconds=deadline,
        gpu_available=gpu,
        cpu_available=cpu,
    )

    assert result["recommended_profile"] == expected

    assert result["execution_authorized"] is False
    assert result["automatic_execution"] is False
    assert result["energy_optimized"] is False
    assert result["carbon_optimized"] is False


def test_unknown_workload():

    assert advise(
        signature={**SIGNATURE, "matrix_size": 256}
    )["recommended_profile"] is None


def test_kubernetes_blocked():

    assert advise(
        environment="kubernetes",
        gpu_available=True,
    )["recommended_profile"] is None


def test_unready_node():

    assert advise(
        ready=False,
        gpu_available=True,
    )["recommended_profile"] is None


def test_insufficient_cpu():

    assert advise(
        available_cpu=2000,
        gpu_available=True,
    )["recommended_profile"] is None


def test_insufficient_memory():

    assert advise(
        available_memory=256,
        gpu_available=True,
    )["recommended_profile"] is None


def test_runtime_bounds():

    result = advise(gpu_available=True)

    assert {
        item["profile"]: item["estimated_compute_seconds"]
        for item in result["candidates"]
    } == {
        CPU: 14,
        GPU: 2,
    }


@pytest.mark.parametrize("value", [0, -1, True, 90000])
def test_invalid_deadline(value):

    with pytest.raises(ValueError):
        advise(deadline_seconds=value)
