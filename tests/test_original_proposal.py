from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.app.services import dag_schedule, measured_container, measurement_calibration, node_capabilities
from backend.app.services.migration_preview import RestartMigration, evaluate_restart
from backend.app.services.qualified_precision import PrecisionRequest, select
from backend.app.services.renewable_inventory import RenewableReading, measured_cores
from backend.app.controlled_execution import Ledger
from backend.app.local_rbac import permission_allowed

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
HASH = "a" * 64


def test_dag_protects_critical_dependencies_and_reserves_twenty_percent():
    request = dag_schedule.Schedule(
        tasks=[
            {"name": "input", "runtime_seconds": 10, "criticality": "best_effort"},
            {"name": "critical", "dependencies": ["input"], "runtime_seconds": 10, "criticality": "critical"},
            {"name": "flexible", "runtime_seconds": 10, "criticality": "best_effort"},
        ],
        deadline=NOW + timedelta(seconds=80),
        forecasts=[
            {"start": NOW, "end": NOW + timedelta(seconds=30), "intensity": 500, "issued": NOW, "source": "series"},
            {"start": NOW + timedelta(seconds=50), "end": NOW + timedelta(seconds=70),
             "intensity": 200, "issued": NOW, "source": "series"},
        ],
    )
    result = dag_schedule.plan(request, NOW)
    assert result["reserve_seconds"] == 10
    assert [row["planned_start"] for row in result["tasks"]] == [
        NOW, NOW + timedelta(seconds=10), NOW + timedelta(seconds=50),
    ]
    assert result["tasks"][0]["protected"]
    request.tasks[0].dependencies.append("critical")
    with pytest.raises(ValueError, match="cycle"):
        dag_schedule.plan(request, NOW)


def test_precision_checks_identity_hardware_accuracy_and_critical_latency():
    profile = {"node_uid": "a", "device": "cuda", "model_sha256": HASH, "dataset_sha256": HASH,
               "evidence_sha256": HASH, "validation_samples": 100, "worst_latency_ms": 12}
    request = PrecisionRequest(
        model_sha256=HASH, dataset_sha256=HASH, accuracy_floor=".95", deadline_ms=20, critical=True,
        profiles=[{**profile, "precision": "int4", "correct": 94},
                  {**profile, "precision": "int8", "correct": 96},
                  {**profile, "precision": "fp16", "correct": 98}],
    )
    assert select(request, {("a", "cuda", "int4"), ("a", "cuda", "int8")}).precision == "int8"
    assert select(request, {("b", "cuda", "fp16")}) is None


def test_mape_uses_held_out_wall_meter_runs_and_uncertainty():
    rows = [
        {"run_uid": str(index), "component_joules": 50, "wall_joules": 100,
         "wall_uncertainty_joules": 10, "trace_sha256": str(index) * 64}
        for index in range(4)
    ]
    request = measurement_calibration.Calibration(
        meter_id="test-meter", calibration_sha256=HASH, fit=rows[:2], validation=rows[2:],
    )
    result = measurement_calibration.qualify(request)
    assert Decimal(result["mape_percent"]) == 0
    assert not result["target_met_with_reference_uncertainty"]
    request.validation[0] = request.fit[0]
    with pytest.raises(ValueError, match="distinct"):
        measurement_calibration.qualify(request)


def test_migration_rejects_negative_net_benefit_and_critical_work():
    request = RestartMigration(
        current_node="a", target_node="b", remaining_current_gco2e=2, remaining_target_gco2e=1,
        transfer_gco2e=0, minimum_saving_gco2e=".1", cooldown_seconds=60, last_migration_at=None,
        critical=True, restartable=True, target_ready=True, checkpoint_bytes=2**30,
        available_bytes_per_second=2**30, network_joules_per_gib=3600000, restart_seconds=1,
        checkpoint_seconds=1, target_compute_seconds=5, checkpoint_restart_joules=0,
        overhead_intensity=100, deadline=NOW + timedelta(seconds=6),
    )
    result = evaluate_restart(request, NOW)
    assert {"deadline", "protected_or_nonrestartable", "insufficient_net_saving"} <= set(result["blockers"])


def test_renewable_meter_only_counts_uncommitted_supply():
    reading = RenewableReading(node_uid="physical", meter_id="meter", observed_at=NOW, source_sha256=HASH,
                               renewable_watts=36, committed_watts=15, uncertainty_watts=2)
    policy = dict(reserve_per_core_watts=Decimal(10), renewable_pool=4, used_renewable=1,
                  stable_pool=6, used_stable=2)
    assert measured_cores(reading, "physical", NOW, **policy).green_free == 1
    with pytest.raises(ValueError, match="stale"):
        measured_cores(reading, "physical", NOW + timedelta(seconds=121), **policy)


def test_heterogeneous_inventory_does_not_infer_unadvertised_devices():
    def node(name, arch, ready, resources):
        return {"metadata": {"name": name, "uid": name, "labels": {"kubernetes.io/arch": arch}},
                "status": {"conditions": [{"type": "Ready", "status": ready}],
                           "allocatable": {"cpu": "2", "memory": "1Gi", "pods": "8", **resources}}}
    snapshot = {"collected_at": NOW.timestamp(), "pods": [], "nodes": [
        node("arm", "arm64", "True", {"example.test/npu": "2"}),
        node("x86", "amd64", "False", {"nvidia.com/gpu": "1"}),
    ]}
    arm, x86 = node_capabilities.discover(snapshot, NOW, npu_resources={"example.test/npu"})
    assert arm["placement_eligible"] and arm["extended_resources"] == {"example.test/npu": 2}
    assert not x86["placement_eligible"] and x86["extended_resources"] == {"nvidia.com/gpu": 1}


def test_scoped_scheduled_release_is_once_only_and_lock_revokes(tmp_path, monkeypatch):
    monkeypatch.setenv("CARBONFLOW_SCHEDULED_ENFORCEMENT", "1")
    launches = []
    clock = [100.0]
    selection = {"node": "qualified", "profile": "research-k8s-cpu", "deadline": 220,
                 "green_cores": True, "estimated_end_to_end_seconds": 87}
    monkeypatch.setattr(measured_container, "recommend", lambda *_, **__: selection)
    def submit(*args):
        launches.append(args)
        return "submitted", "uid"
    adapter = SimpleNamespace(mode="live", measured_enabled=True, submit_measured=submit)
    ledger = Ledger(tmp_path / "test.sqlite", adapter, lambda: clock[0])
    ledger.set_lock("admin", False)
    identifier = ledger.request("operator", selection=selection)["id"]
    ledger.schedule_release("admin", identifier, 120)
    assert ledger.dispatch_scheduled() is None
    clock[0] = 120
    assert ledger.dispatch_scheduled()["state"] == "submitted"
    assert ledger.dispatch_scheduled() is None
    assert len(launches) == 1
    assert not permission_allowed("operator", "POST", "/api/v1/controlled-execution/schedule-release")


def test_cnsi_withholds_thermal_and_failed_node_decisions():
    from backend.app.services.cnsi_orchestration import Orchestration, advise

    data = Orchestration(
        precision={"model_sha256": HASH, "dataset_sha256": HASH, "accuracy_floor": ".95",
                   "deadline_ms": 20, "critical": True, "profiles": []},
        required_cores=1,
        candidates=[{"node_uid": "failed-node", "ready": False, "temperature_c": 96,
                     "thermal_limit_c": 90, "soc_percent": 28, "battery_powered": True,
                     "battery_state": "conserve", "stable_cores": 2, "used_stable_cores": 1,
                     "renewable_cores": 0, "used_renewable_cores": 0, "core_power_budget_watts": 10,
                     "grid_intensity": 500, "supported_profiles": [["cpu", "fp32"]]}],
    )
    result = advise(data, NOW)
    assert result["recommendation"] is None
    assert result["execution_authorized"] is False
    assert set(result["candidates"][0]["blockers"]) == {
        "node_unavailable", "thermal_limit_or_unknown", "no_qualified_precision_or_runtime",
    }


def test_gpu_power_spikes_and_missing_limits_are_unqualified(monkeypatch):
    from backend.app.services import edge_measurements

    monkeypatch.setattr(edge_measurements.shutil, "which", lambda _: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(edge_measurements.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=(
        "GPU-invalid, 590, 60, 50, 0\nGPU-no-limit, 10, N/A, 50, 0\nGPU-good, 10, 60, 50, 0\n"
    )))
    devices = edge_measurements.gpu_power_snapshot()
    assert devices["GPU-invalid"]["power_w"] is None
    assert devices["GPU-no-limit"]["power_w"] is None
    assert devices["GPU-good"]["power_w"] == 10


def test_projected_credential_uses_executor_tls_and_is_removed(tmp_path):
    import base64
    import json
    from pathlib import Path
    import time

    from tools.renew_executor import broker_config

    token = "header." + base64.urlsafe_b64encode(json.dumps({
        "exp": int(time.time()) + 120,
    }).encode()).decode().rstrip("=") + ".signature"
    source = tmp_path / "token"
    source.write_text(token)
    source.chmod(0o440)
    executor = {"clusters": [{"cluster": {"server": "https://cluster"}}],
                "users": [{"name": "scoped", "user": {"token": "prior"}}]}
    with broker_config(executor, None, source, tmp_path) as filename:
        temporary = Path(filename)
        config = json.loads(temporary.read_bytes())
        assert config["clusters"] == executor["clusters"]
        assert config["users"][0]["user"]["token"] == token
        assert temporary.stat().st_mode & 0o077 == 0
    assert not temporary.exists()
    assert executor["users"][0]["user"]["token"] == "prior"
