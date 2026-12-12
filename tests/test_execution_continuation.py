import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace

import pytest

from backend.app.controlled_execution import Ledger
from backend.app.services import checkpoint_job, dag_execution, measured_container
from backend.app.services.edge_recovery import LABELS, NAMESPACE, RecoveryLedger
from tools import checkpoint_deployment, checkpoint_migrate, edge_battery_enforce

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def test_dag_waits_for_forecast_and_verified_predecessor(tmp_path, monkeypatch):
    monkeypatch.setenv("CARBONFLOW_SCHEDULED_ENFORCEMENT", "1")
    clock = [NOW.timestamp()]
    requests = []
    done = set()
    adapter = SimpleNamespace(
        mode="live", measured_enabled=True,
        submit_measured=lambda identifier, *_: (requests.append(identifier) or "submitted", "uid-" + identifier),
        observe_measured=lambda identifier, uid: ("completed" if identifier in done else "submitted", uid),
    )
    def selection(*args, **kwargs):
        return {"node": "node", "region": "IN-SO", "profile": measured_container.CUDA,
                "estimated_end_to_end_seconds": 10, "green_cores": False}

    monkeypatch.setattr(measured_container, "recommend", selection)
    monkeypatch.setattr(dag_execution, "forecast", lambda region: [
        dag_execution.dag_schedule.Window(start=NOW, end=NOW + timedelta(seconds=20),
                                         issued=NOW, source="fixture", intensity=500),
        dag_execution.dag_schedule.Window(start=NOW + timedelta(seconds=20), end=NOW + timedelta(seconds=60),
                                         issued=NOW, source="fixture", intensity=100),
    ])
    ledger = Ledger(tmp_path / "ledger.sqlite", adapter, clock=lambda: clock[0])
    ledger.set_lock("admin", False)
    dag = ledger.dags.approve("admin", dag_execution.MeasuredDAG(
        tasks=[
            {"name": "a", "profile": measured_container.CUDA, "runtime_seconds": 10, "criticality": "best_effort"},
            {"name": "b", "profile": measured_container.CUDA, "runtime_seconds": 10,
             "criticality": "best_effort", "dependencies": ["a"]},
        ],
        deadline=NOW + timedelta(seconds=100),
    ))
    def tick():
        ledger.dags.tick()
        ledger.dispatch_scheduled()

    tick()
    assert not requests
    clock[0] += 20
    tick()
    assert len(requests) == 1
    tick()
    assert len(requests) == 1
    done.add(requests[0])
    clock[0] += 10
    tick()
    tick()
    assert len(requests) == 2
    done.add(requests[1])
    tick()
    tick()
    assert ledger.dags.status(dag["id"])["state"] == "completed"


def test_battery_suspends_then_verifies_and_resumes(tmp_path, monkeypatch):
    ledger = RecoveryLedger(tmp_path / "recovery.sqlite")
    node = "fixture-node"
    name = "cf-edge-restartable-example"
    monkeypatch.setattr(edge_battery_enforce.socket, "gethostname", lambda: node.upper())
    monkeypatch.setattr(edge_battery_enforce, "previous_action_blocks", lambda *_: False)
    job = {
        "metadata": {"namespace": NAMESPACE, "name": name, "uid": "selected", "resourceVersion": "1",
                     "labels": LABELS.copy()},
        "spec": {"suspend": False, "template": {
            "metadata": {"labels": LABELS.copy()},
            "spec": {"nodeSelector": {"kubernetes.io/hostname": node}},
        }},
        "status": {"active": 1},
    }
    pods = [{"metadata": {"uid": "pilot", "ownerReferences": [
        {"uid": "selected", "kind": "Job", "controller": True},
    ]}, "status": {"phase": "Running"}}]
    def api(action, kind, *args):
        if action == "patch":
            patch = json.loads(args[-1])
            job["spec"]["suspend"] = patch[-1]["value"]
            if job["spec"]["suspend"]:
                job["status"]["active"] = 0
                pods.clear()
            job["metadata"]["resourceVersion"] += "x"
        return copy.deepcopy({"items": pods} if kind == "pods" else job)

    def sample(soc):
        def collect():
            stamp = time.monotonic()
            return [(stamp - offset, {"source": "linux_sysfs", "soc_percent": soc, "ac_online": False,
                                     "batteries": [{"status": "Discharging"}]}) for offset in (4, 2, 0)]
        return collect

    policy = edge_battery_enforce.Policy(job=name, uid="selected", node=node,
                                        expires=datetime.now(timezone.utc) + timedelta(minutes=10))
    assert edge_battery_enforce.reconcile(policy, ledger, api, sample(25)) == "applied"
    assert job["spec"]["suspend"]
    assert edge_battery_enforce.reconcile(policy, ledger, api, sample(35)) == "hold"
    assert edge_battery_enforce.reconcile(policy, ledger, api, sample(45)) == "applied"
    assert not job["spec"]["suspend"]
    job["metadata"]["uid"] = "replacement"
    assert edge_battery_enforce.reconcile(policy, ledger, api, sample(25)) == "identity_changed"


def migration_fixture(tmp_path):
    run = "a" * 32
    policy = checkpoint_migrate.Policy(
        run=run, source_uid="source-id", start_by=NOW + timedelta(minutes=2), device="cpu",
        migration=dict(current_node="a", target_node="b", remaining_current_gco2e=10,
                       remaining_target_gco2e=1, transfer_gco2e=0, minimum_saving_gco2e=1,
                       cooldown_seconds=1, last_migration_at=None, critical=False, restartable=True,
                       target_ready=True, checkpoint_bytes=10, available_bytes_per_second=1000,
                       network_joules_per_gib=5, restart_seconds=1, checkpoint_seconds=1,
                       target_compute_seconds=90, checkpoint_restart_joules=10,
                       overhead_intensity=500, deadline=NOW + timedelta(minutes=15)),
    )
    db = sqlite3.connect(tmp_path / "migration.sqlite")
    db.execute("CREATE TABLE progress(seq INTEGER PRIMARY KEY, run TEXT, state TEXT, job_uid TEXT)")
    source = checkpoint_job.manifest(run, "source", "a", "cpu")
    source["metadata"].update(uid="source-id", resourceVersion="1")
    source["status"] = {"active": 1}
    return policy, db, source


def test_migration_fences_source_and_rolls_back_after_target_failure(tmp_path):
    policy, db, source = migration_fixture(tmp_path)
    target = []
    pod_live = [True]
    def api(action, kind, *args, data=None):
        if kind == "pvc":
            return {"metadata": {"namespace": checkpoint_job.NAMESPACE},
                    "spec": {"accessModes": ["ReadWriteOncePod"]}, "status": {"phase": "Bound"}}
        if action == "create":
            assert source["spec"]["suspend"] and not pod_live[0]
            data["metadata"]["uid"] = "target-id"
            data["status"] = {"active": 1}
            target.append(data)
            return data
        if action == "patch":
            assert json.loads(args[-1])[0]["value"] == "source-id"
            source["spec"]["suspend"] = json.loads(args[-1])[-1]["value"]
            source["status"]["active"] = 0
            return source
        if kind == "pods":
            if pod_live[0]:
                return {"items": [{"metadata": {"ownerReferences": [
                    {"uid": "source-id", "kind": "Job", "controller": True},
                ]}, "status": {"phase": "Running"}}]}
            return {"items": []}
        return target[0] if args[0].endswith("-target") else source

    def tick():
        return checkpoint_migrate.reconcile(db, policy, api, {"a": "a", "b": "b"}, {"a": True, "b": True}, NOW)

    assert tick() == "source_suspending"
    assert tick() == "waiting_for_source_fence"
    assert not target
    pod_live[0] = False
    assert tick() == "waiting_for_target"
    assert len(target) == 1
    target[0]["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    assert tick() == "source_rolling_back"
    assert tick() == "rolled_back"
    assert not source["spec"]["suspend"]


def test_checkpoint_reloads_atomic_progress_with_required_identity(tmp_path, monkeypatch):
    run = "b" * 32
    class Tensor:
        def __matmul__(self, other):
            return self
        def to(self, device):
            return self
        def cpu(self):
            return self

    torch = SimpleNamespace(
        rand=lambda _: Tensor(), manual_seed=lambda _: None, set_num_threads=lambda _: None,
        set_num_interop_threads=lambda _: None, allclose=lambda *a, **k: True,
        backends=SimpleNamespace(cuda=SimpleNamespace(matmul=SimpleNamespace())),
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    import signal
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    monkeypatch.setenv("CF_RUN", run)
    monkeypatch.setenv("CF_DEVICE", "cpu")
    monkeypatch.setenv("CF_RESTORE", "0")
    source = Path(checkpoint_job.__file__).with_name("checkpoint_workload.py.txt").read_text()
    program = source.replace('Path("/checkpoint")', f"Path({str(tmp_path)!r})")
    scope = {}
    exec(compile(program, "checkpoint_workload", "exec"), scope)
    assert json.loads((tmp_path / f"{run}.json").read_text())["completed"] == 768
    monkeypatch.setenv("CF_RESTORE", "1")
    exec(compile(program, "checkpoint_workload", "exec"), {})
    (tmp_path / f"{run}.json").unlink()
    with pytest.raises(ValueError, match="Required checkpoint"):
        exec(compile(program, "checkpoint_workload", "exec"), {})


def test_checkpoint_manifests_leave_measured_namespace_untouched():
    data = checkpoint_deployment.deployment("test-csi")
    assert all(item["metadata"].get("namespace") != "carbonflow-measured" for item in data["items"])
    policy = next(item for item in data["items"] if item["kind"] == "ValidatingAdmissionPolicy")
    assert policy["spec"]["failurePolicy"] == "Fail"
    assert next(item for item in data["items"] if item["kind"] == "PersistentVolumeClaim")["spec"]["accessModes"] == [
        "ReadWriteOncePod",
    ]


def test_broker_bootstrap_requires_trusted_https_and_starts_without_token(tmp_path):
    from tools.renew_executor import bootstrap_config

    ca = tmp_path / "ca.crt"
    ca.write_text("-----BEGIN CERTIFICATE-----\ntest-only\n-----END CERTIFICATE-----\n")
    doc = bootstrap_config("https://cluster:6443", ca)
    assert doc["users"][0]["user"]["token"] == ""
    assert doc["clusters"][0]["cluster"]["server"] == "https://cluster:6443"
    with pytest.raises(ValueError, match="HTTPS"):
        bootstrap_config("http://cluster:6443", ca)


def test_projector_uses_separate_namespace_and_scoped_measured_role():
    from tools.broker_deployment import NAMESPACE, deployment

    items = deployment("qualified-node", "/var/lib/carbonflow/broker-exchange")["items"]
    projector = next(item for item in items if item["kind"] == "Deployment")
    binding = next(item for item in items if item["kind"] == "RoleBinding")
    assert projector["metadata"]["namespace"] == binding["subjects"][0]["namespace"] == NAMESPACE
    assert binding["metadata"]["namespace"] == "carbonflow-measured"
    assert projector["spec"]["template"]["spec"]["automountServiceAccountToken"] is False


def test_measured_only_does_not_construct_a_demo_executor(monkeypatch, tmp_path):
    from backend.app import controlled_adapter
    from fastapi import HTTPException

    calls = []
    monkeypatch.setattr(controlled_adapter, "scoped_executor", lambda *args: calls.append(args) or object())
    adapter = controlled_adapter.build_controlled_adapter({
        "CARBONFLOW_CONTROLLED_MODE": "live", "CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS": "0",
        "CARBONFLOW_MEASURED_ONLY": "1", "CARBONFLOW_MEASURED_EXECUTOR_KUBECONFIG": "/private/config",
    })
    assert calls == [("/private/config", "carbonflow-measured")]
    with pytest.raises(HTTPException, match="Demo execution is disabled"):
        Ledger(tmp_path / "db.sqlite", adapter).request("admin")
