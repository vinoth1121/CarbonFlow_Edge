
"""
CarbonFlow-Edge foreground CPU benchmark.

Version: foreground-v2

Properties:
- No background processes.
- No external termination signals.
- Bounded elapsed-time execution.
- Measurable computation iterations.
- BusyBox AWK-compatible syntax.
- Compatible with restricted container execution.
"""

import shlex


BENCHMARK_VERSION = "foreground-v2"

DEFAULT_DURATION_SECONDS = 120

MIN_DURATION_SECONDS = 1

MAX_DURATION_SECONDS = 120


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
    if (duration < 1 || duration > 120 || duration != int(duration)) {
        print "Invalid duration" > "/dev/stderr"
        exit 1
    }

    print "CarbonFlow Energy Benchmark Started"

    printf "Duration: %d seconds\n", duration

    print "Benchmark version: foreground-v2"

    fflush()

    started = monotonic_seconds()

    previous = started

    count = 0

    checksum = 1

    do {
        for (i = 0; i < 1024; i++) {
            checksum = (checksum * 33 + 17) % 65521
            count++
        }

        now = monotonic_seconds()

        if (now < previous) {
            print "Monotonic clock moved backward" > "/dev/stderr"
            exit 1
        }

        previous = now

    } while (now - started < duration)

    printf "Iterations: %.0f\n", count

    printf "Checksum: %.0f\n", checksum

    printf "Elapsed: %.3f seconds\n", now - started

    print "CarbonFlow Energy Benchmark Completed"
}
'''.strip()


def validate_duration(duration_seconds: int) -> int:
    """Validate the benchmark duration."""

    if type(duration_seconds) is not int:
        raise ValueError(
            "Benchmark duration must be an integer."
        )

    if not (
        MIN_DURATION_SECONDS
        <= duration_seconds
        <= MAX_DURATION_SECONDS
    ):
        raise ValueError(
            "Benchmark duration must be between "
            "1 and 120 seconds."
        )

    return duration_seconds


def build_foreground_benchmark_script(
    duration_seconds: int = DEFAULT_DURATION_SECONDS,
) -> str:
    """
    Build a foreground BusyBox AWK benchmark.

    The shell is replaced by the AWK process using
    exec, avoiding a background worker and the need
    for process termination signals.
    """

    duration = validate_duration(duration_seconds)

    program = shlex.quote(AWK_PROGRAM)

    return (
        "set -eu\n"
        f"exec busybox awk -v duration={duration} "
        f"{program}\n"
    )
