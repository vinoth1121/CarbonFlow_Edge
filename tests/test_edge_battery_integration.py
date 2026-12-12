import copy
import json
import time

from types import SimpleNamespace

import pytest

from tools import edge_battery_monitor as monitor

from backend.app.services.edge_recovery import (
    RecoveryLedger,
    NAMESPACE,
    LABELS,
    proposal,
)


NODE = "test-node"

NAME = "cf-edge-restartable-integration"


def make_job(suspended=False, critical=False):

    labels = dict(LABELS)

    if critical:
        labels["carbonflow.io/criticality"] = "critical"

    return {
        "metadata": {
            "namespace": NAMESPACE,
            "name": NAME,
            "uid": "integration-test-uid",
            "resourceVersion": "100",
            "labels": dict(labels),
        },
        "spec": {
            "parallelism": 1,
            "completions": 1,
            "suspend": suspended,
            "template": {
                "metadata": {
                    "labels": dict(labels),
                },
                "spec": {
                    "nodeSelector": {
                        "kubernetes.io/hostname": NODE,
                    },
                },
            },
        },
        "status": {
            "active": 0 if suspended else 1,
        },
    }


@pytest.fixture
def ledger(tmp_path):

    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)

    return RecoveryLedger(
        directory / "recovery.sqlite3"
    )


def rows(ledger):

    with ledger.db() as db:

        return db.execute(
            "SELECT id,state,payload FROM proposals"
        ).fetchall()


def run_monitor(monkeypatch, ledger, job, soc):

    snapshot = {
        "source": "linux_sysfs",
        "soc_percent": soc,
        "ac_online": False,
        "batteries": [{
            "status": "Discharging",
        }],
    }

    monkeypatch.setattr(
        monitor,
        "collect",
        lambda: [
            (timestamp, copy.deepcopy(snapshot))
            for timestamp in (100, 102, 104)
        ],
    )

    monkeypatch.setattr(
        monitor,
        "battery_snapshot",
        lambda: copy.deepcopy(snapshot),
    )

    monkeypatch.setattr(
        monitor,
        "time",
        SimpleNamespace(
            monotonic=lambda: 104,
            time=time.time,
        ),
    )

    monkeypatch.setattr(
        monitor,
        "socket",
        SimpleNamespace(
            gethostname=lambda: NODE,
        ),
    )

    def fake_kubectl(config, *args):

        assert config == "isolated-test-config"

        assert args == (
            "-n", NAMESPACE,
            "get", "job", NAME,
        )

        return copy.deepcopy(job)

    monkeypatch.setattr(
        monitor,
        "kubectl",
        fake_kubectl,
    )

    monkeypatch.setattr(
        monitor,
        "RecoveryLedger",
        lambda: ledger,
    )

    monkeypatch.setattr(
        "sys.argv",
        [
            "edge_battery_monitor",
            "--job", NAME,
            "--kubeconfig", "isolated-test-config",
            "--create-proposal",
        ],
    )

    monitor.main()


def test_low_battery_creates_proposal(
    monkeypatch, ledger
):

    run_monitor(
        monkeypatch, ledger, make_job(), 29
    )

    result = rows(ledger)

    assert len(result) == 1

    _, state, payload = result[0]

    assert state == "requested"
    assert json.loads(payload)["action"] == "suspend"


def test_duplicate_proposal_blocked(
    monkeypatch, ledger
):

    for _ in range(2):

        run_monitor(
            monkeypatch, ledger, make_job(), 29
        )

    assert len(rows(ledger)) == 1


def test_critical_workload_protected(
    monkeypatch, ledger
):

    run_monitor(
        monkeypatch,
        ledger,
        make_job(critical=True),
        29,
    )

    assert rows(ledger) == []


def test_threshold_boundary(
    monkeypatch, ledger
):

    run_monitor(
        monkeypatch, ledger, make_job(), 30
    )

    assert rows(ledger) == []


def test_normal_running_job_not_resumed(
    monkeypatch, ledger
):

    run_monitor(
        monkeypatch, ledger, make_job(), 88
    )

    assert rows(ledger) == []


def test_resume_after_recorded_suspension(
    monkeypatch, ledger
):

    job = make_job()

    now = time.time() - 180

    identifier = ledger.create(
        proposal(job, NODE, 29, "suspend"),
        now=now,
    )

    ledger.approve(identifier, now=now)

    suspended = copy.deepcopy(job)
    suspended["spec"]["suspend"] = True
    suspended["status"]["active"] = 0

    def simulated_patch(name, operations):

        assert name == NAME

        assert operations[-1] == {
            "op": "replace",
            "path": "/spec/suspend",
            "value": True,
        }

        return copy.deepcopy(suspended)

    outcome = ledger.apply(
        identifier,
        job,
        29,
        simulated_patch,
        now=now,
    )

    assert outcome["state"] == "applied"

    suspended["metadata"]["resourceVersion"] = "101"

    run_monitor(
        monkeypatch, ledger, suspended, 40
    )

    result = rows(ledger)

    assert len(result) == 2

    assert any(
        state == "requested"
        and json.loads(payload)["action"] == "resume"
        for _, state, payload in result
    )
