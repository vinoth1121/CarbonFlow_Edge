
"""
Tests for the foreground-v2 CPU benchmark.
"""

import re
import shutil
import subprocess

import pytest

from backend.app.services.foreground_benchmark import (
    AWK_PROGRAM,
    BENCHMARK_VERSION,
    DEFAULT_DURATION_SECONDS,
    validate_duration,
    build_foreground_benchmark_script,
)


def test_benchmark_version():

    assert BENCHMARK_VERSION == "foreground-v2"


def test_default_duration():

    assert DEFAULT_DURATION_SECONDS == 120


@pytest.mark.parametrize(
    "duration",
    [1, 2, 30, 60, 120],
)
def test_valid_duration(duration):

    assert validate_duration(duration) == duration


@pytest.mark.parametrize(
    "duration",
    [
        0,
        -1,
        121,
        1000,
        True,
        False,
        None,
        "120",
        120.0,
    ],
)
def test_invalid_duration(duration):

    with pytest.raises(ValueError):

        validate_duration(duration)


def test_default_script_duration():

    script = build_foreground_benchmark_script()

    assert "-v duration=120" in script


def test_custom_script_duration():

    script = build_foreground_benchmark_script(2)

    assert "-v duration=2" in script


def test_script_uses_foreground_execution():

    script = build_foreground_benchmark_script()

    assert "exec busybox awk" in script


def test_script_has_no_kill_command():

    script = build_foreground_benchmark_script()

    assert not re.search(
        r"\bkill\b",
        script,
    )


def test_script_has_no_worker_pid():

    script = build_foreground_benchmark_script()

    assert "WORKER_PID" not in script

    assert "$!" not in script


def test_script_has_no_background_loop():

    script = build_foreground_benchmark_script()

    assert "done &" not in script


def test_uses_elapsed_uptime():

    assert "/proc/uptime" in AWK_PROGRAM

    assert "now - started < duration" in AWK_PROGRAM


def test_records_iterations():

    assert "Iterations:" in AWK_PROGRAM

    assert "count++" in AWK_PROGRAM


def test_records_checksum():

    assert "Checksum:" in AWK_PROGRAM

    assert "% 65521" in AWK_PROGRAM


def test_records_elapsed_duration():

    assert "Elapsed:" in AWK_PROGRAM


def test_completion_message():

    assert (
        "CarbonFlow Energy Benchmark Completed"
        in AWK_PROGRAM
    )


def test_shell_syntax():

    script = build_foreground_benchmark_script()

    result = subprocess.run(
        ["/bin/sh", "-n"],
        input=script,
        capture_output=True,
        text=True,
        timeout=5,
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(
    shutil.which("busybox") is None,
    reason="Host BusyBox is not installed",
)
def test_actual_foreground_execution():

    result = subprocess.run(
        [
            "/bin/sh",
            "-c",
            build_foreground_benchmark_script(1),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr

    output = result.stdout

    assert "Benchmark version: foreground-v2" in output

    assert (
        "CarbonFlow Energy Benchmark Completed"
        in output
    )

    iterations = re.search(
        r"Iterations: (\d+)",
        output,
    )

    checksum = re.search(
        r"Checksum: (\d+)",
        output,
    )

    elapsed = re.search(
        r"Elapsed: ([0-9.]+) seconds",
        output,
    )

    assert iterations is not None

    assert checksum is not None

    assert elapsed is not None

    assert int(iterations.group(1)) > 0

    assert int(iterations.group(1)) % 1024 == 0

    assert 0 <= int(checksum.group(1)) < 65521

    assert float(elapsed.group(1)) >= 1


@pytest.mark.skipif(
    shutil.which("busybox") is None,
    reason="Host BusyBox is not installed",
)
def test_awk_rejects_invalid_duration():

    result = subprocess.run(
        [
            "busybox",
            "awk",
            "-v",
            "duration=0",
            AWK_PROGRAM,
        ],
        capture_output=True,
        text=True,
        timeout=5,
    )

    assert result.returncode != 0

    assert "Invalid duration" in result.stderr

    assert (
        "CarbonFlow Energy Benchmark Completed"
        not in result.stdout
    )
