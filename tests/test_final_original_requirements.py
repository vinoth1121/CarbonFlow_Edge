import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import subprocess

import pytest

from backend.app.services import precision_execution, source_fencing
from tools import checkpoint_migrate, cpuidle_optimize

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def test_precision_rejects_changed_artifact_and_unknown_device(tmp_path):
    artifact = tmp_path / "approved.json"
    artifact.write_bytes(b'{"weights":[[1,2],[3,4]]}')
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert precision_execution.load_artifact(artifact, digest)["weights"][0] == [1, 2]
    artifact.write_text('{"weights":[[1,2],[3,5]]}')
    with pytest.raises(ValueError, match="digest"):
        precision_execution.load_artifact(artifact, digest)
    assert not precision_execution.supports(None, "npu", "int4")
    assert precision_execution.supports(None, "cpu", "int4")


def fake_idle(root):
    (root / "isolated").write_text("2-3")
    (root / "online").write_text("0-3")
    for cpu in (0, 1, 2, 3):
        directory = root / f"cpu{cpu}"
        (directory / "topology").mkdir(parents=True)
        (directory / "topology/thread_siblings_list").write_text("2-3" if cpu >= 2 else "0-1")
        for index, (name, latency, disabled) in enumerate((
            ("POLL", 0, "0"), ("C1_ACPI", 1, "0"), ("C2_ACPI", 20, "1"), ("C3_ACPI", 90, "0"),
        )):
            path = directory / "cpuidle" / f"state{index}"
            path.mkdir(parents=True)
            (path / "name").write_text(name)
            (path / "latency").write_text(str(latency))
            (path / "disable").write_text(disabled)


def test_idle_applies_supported_states_and_rolls_back_after_failure(tmp_path):
    fake_idle(tmp_path)
    policy = {"dedicated_cpus": [2, 3], "critical_cpus": [0, 1],
              "maximum_exit_latency_us": 30, "enable_supported_states": ["C2_ACPI"]}
    journal = tmp_path / "test.json"
    with pytest.raises(RuntimeError, match="interrupt"):
        with cpuidle_optimize.applied(tmp_path, journal, policy) as (_, changed):
            assert len(changed) == 4
            assert (tmp_path / "cpu2/cpuidle/state2/disable").read_text() == "0"
            assert (tmp_path / "cpu2/cpuidle/state3/disable").read_text() == "1"
            assert (tmp_path / "cpu0/cpuidle/state2/disable").read_text() == "1"
            raise RuntimeError("interrupt")
    assert (tmp_path / "cpu2/cpuidle/state2/disable").read_text() == "1"
    assert (tmp_path / "cpu2/cpuidle/state3/disable").read_text() == "0"
    assert journal.with_suffix(".restored.json").exists()
    with pytest.raises(ValueError, match="hardware thread"):
        cpuidle_optimize.changes(tmp_path, {2}, {0, 1}, 30)
    with pytest.raises(ValueError, match="unlisted"):
        cpuidle_optimize.changes(tmp_path, {2, 3}, {0, 1}, 30, {"C6"})


def signed_attestation(tmp_path):
    root = tmp_path / "fence"
    root.mkdir()
    private, public, message, raw_signature = (root / name for name in ("key", "public", "message", "signature"))
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private)],
                   timeout=5, check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)],
                   timeout=5, check=True, capture_output=True)
    claim = {"run": "a" * 32, "fence_id": "b" * 32, "node_uid": "source-node", "job_uid": "source-id",
             "held": True, "release_policy": "operator_after_destination_fence",
             "observed_at": NOW.isoformat(), "valid_until": (NOW + timedelta(minutes=5)).isoformat()}
    message.write_bytes(json.dumps(claim, sort_keys=True, separators=(",", ":")).encode())
    subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(private), "-rawin",
                    "-in", str(message), "-out", str(raw_signature)], timeout=5, check=True, capture_output=True)
    return {"claim": claim, "signature": base64.b64encode(raw_signature.read_bytes()).decode("ascii")}, public


def test_fence_denies_tampering_wrong_identity_and_expiry(tmp_path):
    signed, public = signed_attestation(tmp_path)
    sha = hashlib.sha256(public.read_bytes()).hexdigest()

    def verify(document, *, time=NOW, uid="source-node"):
        return source_fencing.verify_attestation(document, public, sha, time, node_uid=uid,
                                                 job_uid="source-id", run="a" * 32)

    assert verify(signed).held
    with pytest.raises(ValueError, match="bound"):
        verify(signed, uid="other-node")
    with pytest.raises(ValueError, match="stale"):
        verify(signed, time=NOW + timedelta(minutes=6))
    signed["claim"]["fence_id"] = "c" * 32
    with pytest.raises(ValueError, match="signature"):
        verify(signed)


def test_unreachable_failover_requires_fence_and_never_resumes_source_after_target_failure(tmp_path):
    from test_execution_continuation import migration_fixture

    policy, db, source = migration_fixture(tmp_path)
    statuses = []
    target = None

    def api(action, kind, *args, data=None):
        nonlocal target
        if kind == "pvc":
            return {"metadata": {"namespace": checkpoint_migrate.checkpoint_job.NAMESPACE},
                    "spec": {"accessModes": ["ReadWriteOncePod"]}, "status": {"phase": "Bound"}}
        if kind == "pods":
            return {"items": [{"metadata": {"ownerReferences": [
                {"uid": "source-id", "kind": "Job", "controller": True},
            ]}, "status": {"phase": "Running"}}]}
        if action == "create":
            statuses.append("create")
            target = data
            target["metadata"]["uid"] = "target-id"
            target["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
            return target
        if action == "patch":
            assert json.loads(args[-1])[-1]["value"] is True
            source["spec"]["suspend"] = True
            statuses.append("suspend")
            return source
        return target if args[0].endswith("-target") else source

    signed, public = signed_attestation(tmp_path)
    fence = source_fencing.verify_attestation(
        signed, public, hashlib.sha256(public.read_bytes()).hexdigest(), NOW,
        node_uid="source-node", job_uid="source-id", run=policy.run,
    )

    def tick(held, unreachable=True):
        return checkpoint_migrate.reconcile(
            db, policy, api, {"a": "a", "b": "b"}, {"a": False, "b": True}, NOW,
            source_unreachable=unreachable, fence=held,
        )

    assert tick(None) == "unreachable_source_fence_unverified" and statuses == []
    assert tick(fence) == "source_suspending" and statuses == ["suspend"]
    assert tick(None) == "unreachable_source_fence_unverified"
    assert tick(fence) == "target_failed_source_fenced"
    assert tick(None, unreachable=False) == "target_failed_source_fenced"
    assert statuses == ["suspend", "create"]
