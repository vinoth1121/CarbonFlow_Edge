"""Fixed-work computation correctness tests."""

import shutil
import subprocess

import pytest

from backend.app.services import fixed_work_benchmark as fw


def make_log(
    target=200_000_000,
    iterations=200_000_000,
    checksum=None,
    elapsed="100.000",
):

    if checksum is None:
        checksum = fw.expected_checksum(iterations)

    return (
        "CarbonFlow Fixed Work Benchmark Started\n"
        "Benchmark version: fixed-work-v1\n"
        f"Target iterations: {target}\n"
        f"Iterations: {iterations}\n"
        f"Checksum: {checksum}\n"
        f"Elapsed: {elapsed} seconds\n"
        "CarbonFlow Fixed Work Benchmark Completed\n"
    )


@pytest.mark.parametrize(
    "iterations",
    [1, 10, 1024, 1025, 10000],
)
def test_checksum_matches_recurrence(iterations):

    value = 1

    for _ in range(iterations):

        value = (value * 33 + 17) % 65521

    assert fw.expected_checksum(iterations) == value


@pytest.mark.parametrize(
    "target",
    [0, -1, True, 1.5, 200_000_001],
)
def test_invalid_target(target):

    with pytest.raises(ValueError):

        fw.build_fixed_work_script(target)


def test_valid_fixed_work_result():

    result = fw.parse_fixed_work_logs(
        make_log()
    )

    assert result["iterations"] == 200_000_000
    assert result["fixed_work_verified"] is True


def test_incomplete_work_rejected():

    with pytest.raises(ValueError):

        fw.parse_fixed_work_logs(
            make_log(iterations=199_999_999)
        )


def test_incorrect_checksum_rejected():

    valid = fw.expected_checksum(200_000_000)

    with pytest.raises(ValueError):

        fw.parse_fixed_work_logs(
            make_log(checksum=(valid + 1) % 65521)
        )


@pytest.mark.parametrize(
    "elapsed",
    ["0.000", "361.000", "-1.000"],
)
def test_invalid_elapsed_rejected(elapsed):

    with pytest.raises(ValueError):

        fw.parse_fixed_work_logs(
            make_log(elapsed=elapsed)
        )


def test_foreground_script():

    script = fw.build_fixed_work_script()

    assert script.startswith("set -eu\nexec busybox awk")
    assert "-v target=200000000" in script


def test_real_awk_computation():

    awk = shutil.which("awk")

    if not awk:
        pytest.skip("Host AWK unavailable")

    target = 2_000_003

    completed = subprocess.run(
        [
            awk,
            "-v",
            f"target={target}",
            fw.AWK_PROGRAM,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )

    result = fw.parse_fixed_work_logs(
        completed.stdout,
        expected_iterations=target,
    )

    assert result["iterations"] == target
    assert result["fixed_work_verified"] is True
