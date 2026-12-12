"""Temporarily optimize kernel idle-state availability on dedicated CPUs."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import time

from backend.app.local_auth import private_directory
from backend.app.services.dag_execution import private_json
from backend.app.services.edge_power import idle_delta, idle_snapshot

CPU_ROOT = Path("/sys/devices/system/cpu")


def cpus(text):
    result = set()
    for segment in filter(None, text.strip().split(",")):
        if not re.fullmatch(r"[0-9]{1,5}(?:-[0-9]{1,5})?", segment):
            raise ValueError("Invalid kernel CPU list")
        endpoints = list(map(int, segment.split("-")))
        if endpoints[-1] < endpoints[0]:
            raise ValueError("Invalid kernel CPU interval")
        result.update(range(endpoints[0], endpoints[-1] + 1))
    return result


def changes(root, selected, protected, budget, enable_states=frozenset()):
    if (not selected or selected & protected or not protected or type(budget) is not int
            or not 1 <= budget <= 100_000):
        raise ValueError("Dedicated CPUs, protected CPUs and a latency budget are required")
    if not selected <= cpus((root / "isolated").read_text()) or not selected <= cpus((root / "online").read_text()):
        raise ValueError("Optimization requires online kernel-isolated CPUs")
    output = []
    for cpu in sorted(selected):
        cpu_root = root / f"cpu{cpu}"
        if not cpus((cpu_root / "topology/thread_siblings_list").read_text()) <= selected:
            raise ValueError("Each hardware thread in a selected core must be dedicated")
        states = []
        for path in sorted((cpu_root / "cpuidle").glob("state[0-9]*")):
            if not re.fullmatch(r"state[0-9]+", path.name):
                continue
            name = (path / "name").read_text().strip()
            latency = int((path / "latency").read_text())
            before = (path / "disable").read_text().strip()
            if before not in {"0", "1"} or latency < 0:
                raise ValueError("Unrecognized idle-state setting")
            # Keep firmware/system-disabled states disabled. The kernel idle
            # governor chooses residency among supported enabled states.
            if name.upper() not in {"POLL", "POLLING"}:
                states.append((path, name, latency, before))
        if not any(0 <= latency <= budget and disabled == "0" for _, _, latency, disabled in states):
            raise ValueError("No enabled supported idle state meets the latency budget")
        supported = {name for _, name, latency, _ in states if latency <= budget}
        if not enable_states <= supported:
            raise ValueError("Requested idle state is unlisted or exceeds the exit latency budget")
        for path, name, latency, before in states:
            after = "1" if latency > budget else "0" if name in enable_states else before
            if before != after:
                output.append({"cpu": cpu, "state": path.name, "name": name, "before": before, "after": after})
    return output


def state_file(root, row):
    if type(row["cpu"]) is not int or row["cpu"] < 0 or not re.fullmatch(r"state[0-9]+", row["state"]):
        raise ValueError("Invalid idle-state journal identity")
    directory = root / f"cpu{row['cpu']}" / "cpuidle" / row["state"]
    if (directory / "name").read_text().strip() != row["name"] or not (
        {row["before"], row["after"]} == {"0", "1"}
    ):
        raise ValueError("Idle-state identity changed")
    return directory / "disable"


def journal_write(path, record):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as output:
        json.dump(record, output)
        output.flush()
        os.fsync(output.fileno())


def restore(root, journal):
    record = private_json(journal)
    if record["boot_id"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip():
        raise ValueError("Journal belongs to another boot")
    failures = []
    for change in reversed(record["changes"]):
        try:
            path = state_file(root, change)
            value = path.read_text().strip()
            if value == change["after"]:
                path.write_text(change["before"])
            if path.read_text().strip() != change["before"]:
                raise RuntimeError("Kernel did not restore the setting")
        except (OSError, ValueError, RuntimeError) as exc:
            failures.append(f"CPU {change['cpu']} {change['state']}: {exc}")
    if failures:
        raise RuntimeError("Idle-state rollback remains incomplete: " + "; ".join(failures))
    journal.rename(journal.with_suffix(".restored.json"))
    return len(record["changes"])


@contextmanager
def applied(root, journal, policy):
    selected, protected = set(policy["dedicated_cpus"]), set(policy["critical_cpus"])
    if any(type(cpu) is not int or cpu < 0 for cpu in selected | protected):
        raise ValueError("Invalid enrolled CPU")
    requested = policy.get("enable_supported_states", [])
    if not isinstance(requested, list) or any(not isinstance(name, str) for name in requested):
        raise ValueError("Supported state names must be explicitly listed")
    proposed = changes(root, selected, protected, policy["maximum_exit_latency_us"], set(requested))
    journal_write(journal, {"boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                            "changes": proposed})
    try:
        for row in proposed:
            path = state_file(root, row)
            if path.read_text().strip() != row["before"]:
                raise ValueError("Idle-state setting changed during validation")
            path.write_text(row["after"])
            if path.read_text().strip() != row["after"]:
                raise RuntimeError("Kernel declined the idle-state change")
        yield selected, proposed
    finally:
        restore(root, journal)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--restore", action="store_true")
    args = parser.parse_args()
    private_directory(args.journal.parent)
    fd = os.open("/run/lock/carbonflow-cpuidle.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
            raise PermissionError("Idle-state lock must be a private regular file")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.restore:
            print(json.dumps({"restored": restore(CPU_ROOT, args.journal)}))
            return
        if args.policy is None:
            parser.error("An administrator-approved idle policy is required")
        policy = private_json(args.policy)
        seconds = policy["observation_seconds"]
        if type(seconds) is not int or not 1 <= seconds <= 15:
            raise ValueError("Bounded observation from 1 to 15 seconds required")
        with applied(CPU_ROOT, args.journal, policy) as (selected, changed):
            start = time.monotonic()
            before = idle_snapshot()
            time.sleep(seconds)
            observations = [row for row in idle_delta(before, idle_snapshot(), time.monotonic() - start)
                            if row["cpu"] in selected]
        print(json.dumps({"changed": changed, "restored": True, "idle_observations": observations}))


if __name__ == "__main__":
    main()
