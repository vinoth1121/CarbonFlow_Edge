import subprocess

import pytest

from tools.edge_core_guard import (
    approved_sets,
    shell_guard,
)


def execute_guard(value):

    command = shell_guard() + """
carbonflow_check_cpuset "$1" || exit 78
echo COMPUTATIONAL_WORKLOAD_STARTED
"""

    return subprocess.run(
        ["sh", "-c", command, "guard-test", value],
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "cpuset",
    approved_sets(),
)
def test_approved_efficiency_cores(cpuset):

    result = execute_guard(cpuset)

    assert result.returncode == 0

    assert "CARBONFLOW_CORE_GUARD_ACCEPTED" in result.stdout

    assert "COMPUTATIONAL_WORKLOAD_STARTED" in result.stdout


@pytest.mark.parametrize(
    "cpuset",
    [
        "",
        "0-1",
        "2-3",
        "4-5",
        "6-7",
        "2,8",
        "7-8",
        "8",
        "8-10",
        "8-11",
        "0-11",
        "12-13",
        "invalid",
        "8-9; echo bypass",
    ],
)
def test_reject_invalid_allocation(cpuset):

    result = execute_guard(cpuset)

    assert result.returncode == 78

    assert "CARBONFLOW_CORE_GUARD_REJECTED" in result.stderr

    assert "COMPUTATIONAL_WORKLOAD_STARTED" not in result.stdout
