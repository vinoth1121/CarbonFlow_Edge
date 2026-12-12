"""Create and move a fixed checkpointable Job between qualified Kubernetes nodes."""
import argparse
import copy
import hashlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.app.local_auth import private_directory
from backend.app.services import checkpoint_job, source_fencing
from backend.app.services.dag_execution import private_json
from backend.app.services.edge_recovery import owned_pods
from backend.app.services.migration_preview import RestartMigration, evaluate_restart
from backend.app.services.measured_container import environments
from backend.app.services.node_capabilities import discover, DEVICE
from backend.app.services.scheduler_research import STATE


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    run: str = Field(pattern=r"^[a-f0-9]{32}$")
    source_uid: str | None = None
    start_by: AwareDatetime
    migration: RestartMigration
    device: str = Field(pattern=r"^(cpu|cuda)$")
    fence_key_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def qualification(policy, inventory, now):
    discovered = {entry["name"]: entry for entry in discover(inventory, now)}
    qualified = {node["node_name"]: node for node in environments().values()}
    placements = {}
    eligible = {}
    raw = {node["metadata"]["name"]: node for node in inventory["nodes"]}
    for name in (policy.migration.current_node, policy.migration.target_node):
        hardware = qualified.get(name)
        if hardware is None or hardware["image"] != checkpoint_job.IMAGE:
            raise ValueError("Node/workload evidence is absent")
        placements[name] = hardware["hostname"]
        entry = discovered.get(name)
        eligible[name] = bool(
            entry and entry["uid"] == hardware["node_uid"] and entry["placement_eligible"]
            and entry["free_millicores"] >= 2000 and entry["free_memory_bytes"] >= 2 * 2**30
            and entry["free_pod_slots"] >= 1
            and (policy.device != "cuda" or entry["extended_resources"].get(DEVICE, 0) >= 1)
            and any(hardware["image"] in image.get("names", ()) for image in raw[name]["status"].get("images", ()))
        )
    return placements, eligible


def validate(job, expected, uid=None):
    metadata = job["metadata"]
    template, approved = (record["spec"]["template"]["spec"] for record in (job, expected))
    if (
        not metadata.get("uid") or (uid is not None and metadata["uid"] != uid)
        or metadata.get("deletionTimestamp")
        or metadata["name"] != expected["metadata"]["name"]
        or metadata["namespace"] != checkpoint_job.NAMESPACE
        or metadata.get("labels", {}).get("carbonflow.io/checkpoint-run")
        != expected["metadata"]["labels"]["carbonflow.io/checkpoint-run"]
        or template["nodeSelector"] != approved["nodeSelector"]
        or len(template["containers"]) != 1
        or any(template["containers"][0].get(key) != approved["containers"][0][key]
               for key in ("command", "env", "image"))
        or len(template["volumes"]) != 1
        or template["volumes"][0]["persistentVolumeClaim"]["claimName"] != checkpoint_job.CLAIM
    ):
        raise ValueError("Checkpoint Job no longer matches the approved identity")


def quiescent(job, pods):
    return not job.get("status", {}).get("active") and all(
        pod.get("status", {}).get("phase") in {"Succeeded", "Failed"}
        for pod in owned_pods(job, pods)
    )


def condition(job, kind):
    return any(row.get("type") == kind and row.get("status") == "True"
               for row in job.get("status", {}).get("conditions", ()))


def transition(db, run, state, job_uid=None):
    db.execute("INSERT INTO progress (run,state,job_uid) VALUES (?,?,?)", (run, state, job_uid))
    db.commit()


def reconcile(db, policy, api, placements, eligible, now, *, start=False, source_unreachable=False, fence=None):
    """Journal before every write. An uncertain create is never repeated."""
    run = policy.run
    ns = checkpoint_job.NAMESPACE
    db.execute("CREATE TABLE IF NOT EXISTS migration_scope (run TEXT PRIMARY KEY, digest TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS failover_fence (id TEXT PRIMARY KEY, run TEXT UNIQUE NOT NULL)")
    scope = db.execute("SELECT digest FROM migration_scope WHERE run = ?", (run,)).fetchone()
    digest = hashlib.sha256(policy.model_dump_json().encode()).hexdigest()
    if scope is not None and scope[0] != digest:
        raise ValueError("Migration policy changed after fencing authorization")
    record = db.execute("SELECT state FROM progress WHERE run = ? ORDER BY seq DESC LIMIT 1", (run,)).fetchone()
    state = record[0] if record else "new"
    fence_binding = db.execute("SELECT id FROM failover_fence WHERE run = ?", (run,)).fetchone()
    hard_fence = fence is not None and (
        fence.run == run and fence.job_uid == policy.source_uid and fence.held
        and fence.observed_at <= now < fence.valid_until
    ) and (fence_binding is None or fence_binding[0] == fence.fence_id)
    requires_fence = source_unreachable or fence_binding is not None
    source_expected = checkpoint_job.manifest(run, "source", placements[policy.migration.current_node], policy.device)
    target_expected = checkpoint_job.manifest(run, "target", placements[policy.migration.target_node], policy.device)

    def persist(next_state, job_uid=None):
        transition(db, run, next_state, job_uid)
        return next_state

    def patch(job, suspend, next_state):
        metadata = job["metadata"]
        operations = [
            {"op": "test", "path": "/metadata/uid", "value": metadata["uid"]},
            {"op": "test", "path": "/metadata/resourceVersion", "value": metadata["resourceVersion"]},
            {"op": "test", "path": "/spec/suspend", "value": job["spec"]["suspend"]},
            {"op": "replace", "path": "/spec/suspend", "value": suspend},
        ]
        persist(next_state)
        api("patch", "job", metadata["name"], "--type=json", "-p", json.dumps(operations))
        return next_state

    storage = api("get", "pvc", checkpoint_job.CLAIM)
    if storage["metadata"]["namespace"] != ns or storage["spec"]["accessModes"] != ["ReadWriteOncePod"] or (
        storage["status"].get("phase") != "Bound"
    ):
        raise ValueError("A bound single-writer checkpoint claim is required")
    fits_wall_deadline = now + timedelta(seconds=300) <= policy.migration.deadline
    if start:
        if (state != "new" or policy.source_uid or now >= policy.start_by or not fits_wall_deadline
                or not eligible[policy.migration.current_node] or policy.migration.critical):
            raise ValueError("New and unexpired start authorization required")
        persist("source_creating")
        api("create", "-f", "-", data=source_expected)
        return persist("source_running")
    if state in ("completed", "rolled_back", "source_completed", "target_failed_source_fenced"):
        return state
    if not policy.source_uid:
        raise ValueError("Approve exact source Job UID before migration")
    source = api("get", "job", source_expected["metadata"]["name"])
    validate(source, source_expected, policy.source_uid)
    source_pods = api("get", "pods", "-l", f"batch.kubernetes.io/job-name={source['metadata']['name']}")["items"]

    if state in ("new", "source_running", "source_creating"):
        if requires_fence and not hard_fence:
            return "unreachable_source_fence_unverified"
        if condition(source, "Complete"):
            return persist("source_completed")
        if (now >= policy.start_by or (
                    not hard_fence and (source["spec"]["suspend"] or condition(source, "Failed")
                                        or not source.get("status", {}).get("active"))
                )
                or not fits_wall_deadline or not eligible[policy.migration.target_node]
                or not evaluate_restart(policy.migration, now)["policy_satisfied"]):
            raise ValueError("Source or migration policy is ineligible")
        db.execute("INSERT INTO migration_scope VALUES (?, ?)", (run, digest))
        if hard_fence:
            db.execute("INSERT INTO failover_fence VALUES (?, ?)", (fence.fence_id, run))
            if source["spec"]["suspend"]:
                return persist("source_suspending")
        return patch(source, True, "source_suspending")
    if state == "source_suspending":
        if requires_fence and not hard_fence:
            return "unreachable_source_fence_unverified"
        if not source["spec"]["suspend"] or (not hard_fence and not quiescent(source, source_pods)):
            return "waiting_for_source_fence"
        if hard_fence and fence_binding is None:
            db.execute("INSERT INTO failover_fence VALUES (?, ?)", (fence.fence_id, run))
        if (now >= policy.start_by or not fits_wall_deadline or not eligible[policy.migration.target_node]
                or not evaluate_restart(policy.migration, now)["policy_satisfied"]):
            if not requires_fence and not hard_fence and fits_wall_deadline and eligible[policy.migration.current_node]:
                return patch(source, False, "source_rolling_back")
            return "source_fenced_rollback_requires_capacity_and_deadline"
        persist("target_creating")
        created = api("create", "-f", "-", data=target_expected)
        validate(created, target_expected)
        state = persist("target_running", created["metadata"]["uid"])
    if state in ("target_creating", "target_running"):
        target = api("get", "job", target_expected["metadata"]["name"])
        binding = db.execute(
            "SELECT job_uid FROM progress WHERE run = ? AND state = 'target_running' ORDER BY seq DESC LIMIT 1",
            (run,),
        ).fetchone()
        validate(target, target_expected, binding[0] if binding else None)
        if binding is None:
            persist("target_running", target["metadata"]["uid"])
        if condition(target, "Complete"):
            return persist("completed")
        target_pods = api("get", "pods", "-l", f"batch.kubernetes.io/job-name={target['metadata']['name']}")["items"]
        if condition(target, "Failed") and quiescent(target, target_pods):
            if requires_fence or hard_fence:
                return persist("target_failed_source_fenced")
            if (source["spec"]["suspend"] and quiescent(source, source_pods)
                    and fits_wall_deadline and eligible[policy.migration.current_node]):
                return patch(source, False, "source_rolling_back")
        return "waiting_for_target"
    if state == "source_rolling_back" and not source["spec"]["suspend"]:
        return persist("rolled_back")
    return state


def main():
    import subprocess

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--kubeconfig", required=True, type=Path)
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("--start", action="store_true")
    parser.add_argument("--fence-attestation", type=Path)
    parser.add_argument("--fence-public-key", type=Path)
    args = parser.parse_args()
    policy = Policy.model_validate(private_json(args.policy))
    now = datetime.now(timezone.utc)
    snapshot = private_json(STATE / "measured-inventory.json", 4 * 1024**2)
    placements, eligible = qualification(policy, snapshot, now)
    source = next(
        (node for node in snapshot["nodes"] if node["metadata"]["name"] == policy.migration.current_node),
        None,
    )
    source_node = next(
        node for node in environments().values() if node["node_name"] == policy.migration.current_node
    )
    if source is not None and source["metadata"].get("uid") != source_node["node_uid"]:
        raise ValueError("Source node identity changed")
    source_unreachable = source is None or not any(
        condition["type"] == "Ready" and condition.get("status") == "True"
        for condition in source["status"].get("conditions", ())
    )
    fence = None
    if args.fence_attestation or args.fence_public_key:
        if not (args.fence_attestation and args.fence_public_key and policy.fence_key_sha256):
            parser.error("Attestation, public key and enrolled key digest are required")
        fence = source_fencing.read_attestation(
            args.fence_attestation, args.fence_public_key, policy.fence_key_sha256, now,
            node_uid=source_node["node_uid"], job_uid=policy.source_uid, run=policy.run,
        )
    private_directory(args.journal.parent)

    def api(*argv, data=None):
        if argv[0] == "create":
            dry_run = ("create", "--dry-run=server", "-f", "-")
            denied = copy.deepcopy(data)
            denied["spec"]["template"]["spec"]["containers"][0]["command"] = ["python", "-c", "pass"]
            try:
                invoke(dry_run, denied)
            except subprocess.CalledProcessError as exc:
                if "Measured Job rejected by fixed measured profile" not in exc.stderr:
                    raise RuntimeError("Cannot verify the checkpoint admission policy") from None
            else:
                raise RuntimeError("Checkpoint admission allowed a modified command")
            invoke(dry_run, data)
        return invoke(argv, data)

    def invoke(argv, data):
        result = subprocess.run([
            "kubectl", "--kubeconfig", str(args.kubeconfig), "--request-timeout=8s",
            "-n", checkpoint_job.NAMESPACE, *argv, "-o", "json",
        ], input=json.dumps(data) if data is not None else None,
            text=True, capture_output=True, timeout=12, check=True)
        return json.loads(result.stdout)

    os.umask(0o077)
    lock = os.open(args.journal.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(args.journal, timeout=5)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS progress (seq INTEGER PRIMARY KEY, run TEXT, state TEXT, job_uid TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP)")
            print(reconcile(
                db, policy, api, placements, eligible, now, start=args.start,
                source_unreachable=source_unreachable, fence=fence,
            ))


if __name__ == "__main__":
    main()
