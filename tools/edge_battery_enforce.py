"""Enforce a private, expiring per-Job battery policy using the recovery ledger."""
import argparse
import fcntl
import hashlib
import os
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import time
from contextlib import closing

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.app.controlled_adapter import read_private_config
from backend.app.services.dag_execution import private_json
from backend.app.services.edge_recovery import NAMESPACE, RecoveryLedger, proposal
from tools.edge_battery_monitor import collect, decision, kubectl, previous_action_blocks


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job: str = Field(pattern=r"^cf-edge-restartable-[a-z0-9][a-z0-9-]{0,34}$")
    uid: str = Field(min_length=1, max_length=128)
    node: str = Field(min_length=1, max_length=253)
    expires: AwareDatetime


def reconcile(policy, ledger, api, sample=collect):
    if policy.node.casefold() != socket.gethostname().casefold() or policy.expires <= datetime.now(timezone.utc):
        return "policy_inactive"
    job = api("get", "job", policy.job)
    if job["metadata"]["uid"] != policy.uid:
        return "identity_changed"
    pods = api("get", "pods", "-l", f"batch.kubernetes.io/job-name={policy.job}")["items"]
    with closing(ledger.db()) as db:
        rows = db.execute("""
            SELECT p.id, p.state, p.payload, a.verified
            FROM proposals AS p LEFT JOIN recovery_attempts AS a USING (id)
            ORDER BY p.created DESC
        """).fetchall()
    relevant = [(identifier, state, json.loads(raw), verified) for identifier, state, raw, verified in rows
                if json.loads(raw)["uid"] == policy.uid]
    if any(state in ("applying", "unknown") for _, state, _, _ in relevant):
        return "mutation_unresolved"
    for identifier, state, payload, verified in relevant:
        if state == "applied" and verified is None:
            if not ledger.verify(identifier, job, pods):
                return "waiting_for_" + payload["action"] + "_verification"
            break

    samples = sample()
    action = decision(samples, time.monotonic())
    if action == "hold" or policy.expires <= datetime.now(timezone.utc):
        return "hold"
    soc = samples[-1][1]["soc_percent"]
    try:
        payload = proposal(job, policy.node, soc, action)
    except (ValueError, KeyError, TypeError):
        return "ineligible"
    if previous_action_blocks(ledger, payload):
        return "cooldown"

    identifier = ledger.create(payload)
    ledger.approve(identifier)
    result = ledger.apply(
        identifier, job, soc,
        lambda name, operations: api("patch", "job", name, "--type=json", "-p", json.dumps(operations)),
        pods=pods,
    )
    return result["state"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--kubeconfig", required=True, type=Path)
    args = parser.parse_args()
    policy = Policy.model_validate(private_json(args.policy))
    read_private_config(args.kubeconfig)
    ledger = RecoveryLedger()
    key = hashlib.sha256(policy.uid.encode()).hexdigest()
    lock = os.open(ledger.path.parent / (f"battery-{key}.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(reconcile(policy, ledger, lambda *argv: kubectl(str(args.kubeconfig), "-n", NAMESPACE, *argv)))


if __name__ == "__main__":
    main()
