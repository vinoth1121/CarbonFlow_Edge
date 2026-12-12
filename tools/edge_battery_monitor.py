"""Bounded battery-triggered recovery proposal monitor.

Uses genuine local battery telemetry and the existing
approval ledger. Never applies Kubernetes mutations.
"""

import argparse
import json
import math
import re
import socket
import subprocess
import time

from contextlib import closing

from backend.app.services.edge_power import (
    battery_snapshot,
)

from backend.app.services.edge_recovery import (
    RecoveryLedger,
    NAMESPACE,
    proposal,
)


SAMPLE_COUNT = 3
SAMPLE_INTERVAL = 2
MAX_SAMPLE_AGE = 15
COOLDOWN = 120


def valid_soc(value):

    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and 0 <= value <= 100
    )


def decision(samples, now):

    if len(samples) != SAMPLE_COUNT:
        return "hold"

    previous = None

    for timestamp, snapshot in samples:

        if (
            not math.isfinite(timestamp)
            or not 0 <= now - timestamp <= MAX_SAMPLE_AGE
            or (
                previous is not None
                and timestamp - previous < SAMPLE_INTERVAL - 0.1
            )
        ):
            return "hold"

        previous = timestamp

        if (
            snapshot.get("source") != "linux_sysfs"
            or not snapshot.get("batteries")
            or not valid_soc(snapshot.get("soc_percent"))
        ):
            return "hold"

    if all(
        snapshot["soc_percent"] < 30
        and snapshot.get("ac_online") is False
        and all(
            battery.get("status") == "Discharging"
            for battery in snapshot["batteries"]
        )
        for _, snapshot in samples
    ):
        return "suspend"

    if all(
        snapshot["soc_percent"] >= 40
        for _, snapshot in samples
    ):
        return "resume"

    return "hold"


def collect():

    samples = []

    for index in range(SAMPLE_COUNT):

        if index:
            time.sleep(SAMPLE_INTERVAL)

        snapshot = battery_snapshot()

        samples.append((
            time.monotonic(),
            snapshot,
        ))

    return samples


def kubectl(config, *args):

    result = subprocess.run(
        [
            "kubectl",
            "--kubeconfig", config,
            "--request-timeout=10s",
            *args,
            "-o", "json",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )

    return json.loads(result.stdout)


def eligible_proposal(job, node, soc, action):

    try:
        return proposal(job, node, soc, action)

    except (ValueError, KeyError, TypeError):
        return None


def previous_action_blocks(ledger, payload):

    with closing(ledger.db()) as db:

        rows = db.execute(
            "SELECT created,state,payload FROM proposals"
        ).fetchall()

    now = time.time()

    for created, state, raw in rows:

        old = json.loads(raw)

        if old["uid"] != payload["uid"]:
            continue

        if state in ("applying", "unknown"):
            return True

        if (
            state in ("requested", "approved")
            and 0 <= now - created <= COOLDOWN
        ):
            return True

        if (
            state == "applied"
            and 0 <= now - created <= COOLDOWN
        ):
            return True

    return False


def main():

    parser = argparse.ArgumentParser(
        description=__doc__
    )

    parser.add_argument(
        "--job",
        help="Exact enrolled research Job name",
    )

    parser.add_argument(
        "--kubeconfig",
        help="Explicit read-only Kubernetes credential",
    )

    parser.add_argument(
        "--create-proposal",
        action="store_true",
    )

    args = parser.parse_args()

    samples = collect()

    action = decision(
        samples,
        time.monotonic(),
    )

    snapshot = samples[-1][1]

    result = {
        "battery": snapshot,
        "policy_action": action,
        "mutation_performed": False,
        "physical_signal": True,
        "approval_required": True,
    }

    print(json.dumps(result, indent=2))

    if not args.job:

        if args.create_proposal:
            parser.error("--job is required")

        print("BATTERY_OBSERVATION_COMPLETED")
        return

    if not args.kubeconfig:
        parser.error("--kubeconfig is required")

    if not re.fullmatch(
        r"cf-edge-restartable-[a-z0-9][a-z0-9-]{0,34}",
        args.job,
    ):
        parser.error("Invalid research Job name")

    if action == "hold":

        print("NO_ACTION_REQUIRED")
        return

    node = socket.gethostname()

    job = kubectl(
        args.kubeconfig,
        "-n", NAMESPACE,
        "get", "job", args.job,
    )

    # Revalidate physical telemetry after API I/O.

    fresh = battery_snapshot()

    samples[-1] = (
        time.monotonic(),
        fresh,
    )

    if decision(samples, time.monotonic()) != action:

        print("BATTERY_CONDITION_CHANGED")
        return

    payload = eligible_proposal(
        job,
        node,
        fresh["soc_percent"],
        action,
    )

    if payload is None:

        print("NO_ELIGIBLE_RECOVERY_ACTION")
        return

    print(json.dumps(payload, indent=2))

    if not args.create_proposal:

        print("PREVIEW_ONLY")
        return

    ledger = RecoveryLedger()

    if previous_action_blocks(ledger, payload):

        print("COOLDOWN_OR_UNRESOLVED_ACTION")
        return

    identifier = ledger.create(payload)

    print(json.dumps({
        "proposal_id": identifier,
        "state": ledger.get(identifier)["state"],
        "approval_required": True,
        "mutation_performed": False,
    }, indent=2))

    print("RECOVERY_PROPOSAL_CREATED")


if __name__ == "__main__":
    main()
