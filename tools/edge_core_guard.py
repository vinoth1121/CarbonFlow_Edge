"""Fail-closed efficiency-core guard for a bounded research workload."""

from itertools import combinations


def canonical(cpus):

    values = sorted(cpus)

    groups = []

    for cpu in values:

        if groups and cpu == groups[-1][-1] + 1:
            groups[-1].append(cpu)
        else:
            groups.append([cpu])

    return ",".join(
        str(group[0])
        if len(group) == 1
        else f"{group[0]}-{group[-1]}"
        for group in groups
    )


def approved_sets():

    return tuple(
        canonical(pair)
        for pair in combinations((8, 9, 10, 11), 2)
    )


def shell_guard():

    patterns = "|".join(approved_sets())

    return f"""
carbonflow_check_cpuset() {{
    case "$1" in
        {patterns})
            echo CARBONFLOW_CORE_GUARD_ACCEPTED
            return 0
            ;;
        *)
            echo CARBONFLOW_CORE_GUARD_REJECTED >&2
            return 78
            ;;
    esac
}}
"""


def guard_command(workload):

    return (
        shell_guard()
        + """
allowed="$(awk '/^Cpus_allowed_list:/ {print $2}' /proc/self/status)"

echo "CarbonFlow observed CPU affinity: $allowed"

carbonflow_check_cpuset "$allowed" || exit 78
"""
        + workload
    )
