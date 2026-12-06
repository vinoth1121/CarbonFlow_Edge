"""Bounded fixed-work benchmark for equal-computation research."""

import math
import re
import shlex


BENCHMARK_VERSION = "fixed-work-v1"

TARGET_ITERATIONS = 200_000_000

MAX_ITERATIONS = 200_000_000

MAX_RUNTIME_SECONDS = 360


AWK_PROGRAM = r'''
function monotonic_seconds(    line, fields, rc) {
    rc = (getline line < "/proc/uptime")
    close("/proc/uptime")

    if (rc != 1 || line !~ /^[0-9]+[.][0-9]+[ \t]/) {
        print "Cannot read monotonic uptime" > "/dev/stderr"
        exit 1
    }

    split(line, fields)

    return fields[1] + 0
}

BEGIN {
    if (target < 1 || target > 200000000 ||
        target != int(target)) {
        print "Invalid iteration target" > "/dev/stderr"
        exit 1
    }

    print "CarbonFlow Fixed Work Benchmark Started"
    print "Benchmark version: fixed-work-v1"
    printf "Target iterations: %.0f\n", target
    fflush()

    started = monotonic_seconds()
    previous = started

    count = 0
    checksum = 1

    while (count < target) {

        batch = target - count

        if (batch > 1024) {
            batch = 1024
        }

        for (i = 0; i < batch; i++) {
            checksum = (checksum * 33 + 17) % 65521
            count++
        }

        now = monotonic_seconds()

        if (now < previous) {
            print "Monotonic clock moved backward" > "/dev/stderr"
            exit 1
        }

        if (now - started > 360) {
            print "Fixed work exceeded runtime limit" > "/dev/stderr"
            exit 1
        }

        previous = now
    }

    printf "Iterations: %.0f\n", count
    printf "Checksum: %.0f\n", checksum
    printf "Elapsed: %.3f seconds\n", now - started

    print "CarbonFlow Fixed Work Benchmark Completed"
}
'''.strip()


def validate_target(iterations):

    if (
        type(iterations) is not int
        or not 1 <= iterations <= MAX_ITERATIONS
    ):

        raise ValueError("Invalid fixed-work target")

    return iterations


def expected_checksum(iterations):

    validate_target(iterations)

    modulus = 65521

    multiplier = pow(
        33, iterations, modulus
    )

    geometric_sum = (
        (multiplier - 1)
        * pow(32, -1, modulus)
    ) % modulus

    return (
        multiplier + 17 * geometric_sum
    ) % modulus


def build_fixed_work_script(
    iterations=TARGET_ITERATIONS,
):

    target = validate_target(iterations)

    return (
        "set -eu\n"
        f"exec busybox awk -v target={target} "
        f"{shlex.quote(AWK_PROGRAM)}\n"
    )


def parse_fixed_work_logs(
    logs,
    expected_iterations=TARGET_ITERATIONS,
):

    validate_target(expected_iterations)

    pattern = (
        r"CarbonFlow Fixed Work Benchmark Started\n"
        r"Benchmark version: fixed-work-v1\n"
        r"Target iterations: ([0-9]+)\n"
        r"Iterations: ([0-9]+)\n"
        r"Checksum: ([0-9]+)\n"
        r"Elapsed: ([0-9]+[.][0-9]+) seconds\n"
        r"CarbonFlow Fixed Work Benchmark Completed"
    )

    match = re.fullmatch(
        pattern,
        logs.strip(),
    )

    if match is None:

        raise ValueError("Invalid benchmark log")

    target = int(match.group(1))
    iterations = int(match.group(2))
    checksum = int(match.group(3))
    elapsed = float(match.group(4))

    if not (
        target == iterations == expected_iterations
    ):

        raise ValueError("Fixed work not completed exactly")

    if checksum != expected_checksum(iterations):

        raise ValueError("Benchmark checksum mismatch")

    if not (
        math.isfinite(elapsed)
        and 0 < elapsed <= MAX_RUNTIME_SECONDS
    ):

        raise ValueError("Invalid benchmark duration")

    return {
        "benchmark_version": BENCHMARK_VERSION,
        "target_iterations": target,
        "iterations": iterations,
        "checksum": checksum,
        "elapsed_seconds": elapsed,
        "iterations_per_second": iterations / elapsed,
        "fixed_work_verified": True,
    }
