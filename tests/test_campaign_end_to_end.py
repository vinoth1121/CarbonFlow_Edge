"""Offline integration tests using preserved F02 evidence."""

import json

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from tools import campaign_runner as runner
from tools import campaign_controller as cc

from backend.app.services.energy_qualification import (
    EnergyQualificationResult,
)


F02 = Path("evidence/F02")


def read(name):
    return json.loads((F02 / name).read_text())


@pytest.mark.parametrize("invalid_gap", [False, True])
def test_campaign_execution_replay(
    monkeypatch, tmp_path, invalid_gap
):

    # All writes stay inside pytest's temporary directory.
    directory = tmp_path / "runs" / "C01"

    cc.verify_manifest(F02)

    execution = read("execution-evidence.json")
    computation = read("computation.json")
    measurement = read("energy-measurement.json")
    raw = read("prometheus-raw-energy.json")
    original = read("raw-energy-recalculation.json")

    before = runner.baseline()["database"]

    runtime = runner.baseline()["runtime_identity"]

    sample = {
        "timestamp": runner.now(),
        "external_power_online": True,
        "power_profile": "balanced",
        "cpu_package_temperature_c": 50,
        "system_load": ["1", "1", "1"],
    }

    monitoring = {
        "health": "up",
        "interval": "2s",
        "timeout": "2s",
        "availability": 1.0,
        "telemetry_age_seconds": 1.0,
    }

    calls = []

    for attribute in (
        "PROFILE",
        "EXPECTED_PROFILE",
        "EXPECTED_RESOURCES",
    ):
        monkeypatch.setattr(
            runner,
            attribute,
            getattr(runner, attribute),
        )

    runner.configure_profile(1)

    monkeypatch.setattr(runner, "EXECUTE", True)

    monkeypatch.setattr(
        runner,
        "output_directory",
        lambda number: directory,
    )

    monkeypatch.setattr(
        runner,
        "preflight",
        lambda number: {
            "database": before,
            "reference": execution,
            "environment": sample,
            "runtime_identity": runtime,
            "plan_sha256": cc.PLAN_HASH,
            "baseline_sha256": cc.BASELINE_HASH,
        },
    )

    monkeypatch.setattr(
        runner,
        "observe_idle",
        lambda *args: [sample],
    )

    monkeypatch.setattr(
        runner,
        "environment",
        lambda: sample,
    )

    monkeypatch.setattr(
        runner,
        "runtime_identity",
        lambda: runtime,
    )

    monkeypatch.setattr(
        runner,
        "verify_execution_gate",
        lambda: None,
    )

    monkeypatch.setattr(
        runner,
        "verify_monitoring",
        lambda: monitoring,
    )

    def database_state():

        return {
            "workloads":
                before["workloads"] + calls.count("register"),
            "workload_runs":
                before["workload_runs"] + calls.count("submit"),
            "workload_energy_measurements":
                before["workload_energy_measurements"]
                + calls.count("collect"),
            "scheduling_decisions":
                before["scheduling_decisions"],
        }

    monkeypatch.setattr(
        runner,
        "database_state",
        database_state,
    )

    # Reuse validated feature structure for offline testing.
    # This is not a new experimental observation.
    preview = (
        Path(__file__).resolve().parents[1]
        / "evidence/campaign-v1/runs/C01/pre-registration-telemetry.json"
    )

    telemetry = json.loads(preview.read_text())

    def archive_pre(destination):

        cc.validate_features(telemetry)

        runner.save(
            destination,
            "pre-registration-telemetry.json",
            telemetry,
        )

        return telemetry

    monkeypatch.setattr(
        runner,
        "archive_pre_registration",
        archive_pre,
    )

    def archive_execution(destination, observed):

        data = read("execution-telemetry.json")

        runner.save(
            destination,
            "execution-telemetry.json",
            data,
        )

        return data

    monkeypatch.setattr(
        runner,
        "archive_execution_metrics",
        archive_execution,
    )

    run = SimpleNamespace(
        id=execution["run_id"],
        workload_id=execution["workload_id"],
        status="succeeded",
        attempt=1,
        execution_profile=execution["execution_profile"],
        job_name=execution["job_name"],
        kubernetes_uid=execution["job_uid"],
    )

    record = SimpleNamespace(
        observed_energy_joules=Decimal(
            str(original["observed_energy_joules"])
        ),
        observed_average_power_watts=Decimal(
            str(original["observed_average_power_watts"])
        ),
        coverage_percent=Decimal(
            str(original["coverage_percent"])
        ),
        largest_sample_gap_seconds=Decimal(
            str(original["largest_sample_gap_seconds"])
        ),
        sample_count=original["sample_count"],
        observed_duration_seconds=Decimal(
            str(original["observed_duration_seconds"])
        ),
        energy_scope=original["energy_scope"],
        extrapolated=original["extrapolated"],
    )

    class FakeSession:

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def scalars(self, statement):
            return SimpleNamespace(all=lambda: [run])

        def get(self, model, identity):

            if model is runner.WorkloadRun:
                assert identity == run.id
                return run

            if model is runner.WorkloadEnergyMeasurement:
                assert identity == measurement["measurement_id"]
                return record

            raise AssertionError("Unexpected database access")

    monkeypatch.setattr(
        runner,
        "SessionLocal",
        FakeSession,
    )

    monkeypatch.setattr(
        runner,
        "snapshot_run",
        lambda value: value,
    )

    identity = SimpleNamespace(
        job_uid=execution["job_uid"],
        job_name=execution["job_name"],
        pod_uid=execution["pod_uid"],
        pod_name=execution["pod_name"],
        node_name=execution["node"],
        phase="Succeeded",
        exit_code=0,
        started_at=datetime.fromisoformat(
            execution["started_at"]
        ),
        finished_at=datetime.fromisoformat(
            execution["finished_at"]
        ),
    )

    monkeypatch.setattr(
        runner,
        "get_verified_run_pod",
        lambda value: identity,
    )

    qualification = EnergyQualificationResult(
        **read("qualification.json")
    )

    monkeypatch.setattr(
        runner,
        "read_energy_qualification",
        lambda value: qualification,
    )

    def kubectl(*args):

        if args[:2] == ("get", "job"):
            return json.dumps(read("kubernetes-job.json"))

        if args[:2] == ("get", "pod"):
            return json.dumps(read("kubernetes-pod.json"))

        if args[0] == "logs":
            return (F02 / "benchmark.log").read_text()

        raise AssertionError(f"Unexpected kubectl call: {args}")

    monkeypatch.setattr(runner, "kubectl", kubectl)

    if invalid_gap:

        values = raw["data"]["result"][0]["values"]

        # Removing an interior two-second observation
        # creates an unacceptable four-second gap.
        del values[len(values) // 2]

    def get(url, params=None):

        assert url.endswith("/api/v1/query")

        assert execution["pod_uid"] in params["query"]

        return raw

    monkeypatch.setattr(runner, "get", get)

    # Block unexpected outbound HTTP requests.
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected real network request")

    monkeypatch.setattr(
        requests.sessions.Session,
        "request",
        forbidden,
    )

    def response(status, payload):

        result = requests.Response()

        result.status_code = status

        result._content = json.dumps(
            payload
        ).encode()

        return result

    def fake_post(url, **kwargs):

        if url == runner.BASE + "/workloads":

            assert not calls

            calls.append("register")

            return response(
                201,
                read("workload.json"),
            )

        if url.endswith(
            "/run-energy-benchmark-cpu1000"
        ):

            assert calls == ["register"]

            calls.append("submit")

            return response(
                202,
                read("submission.json"),
            )

        if url.endswith(
            "/energy/runs/" + run.id + "/collect"
        ):

            assert not invalid_gap

            assert calls == ["register", "submit"]

            calls.append("collect")

            return response(200, measurement)

        raise AssertionError(f"Unexpected POST: {url}")

    monkeypatch.setattr(
        runner.requests,
        "post",
        fake_post,
    )

    if invalid_gap:

        with pytest.raises(ValueError):
            runner.run_experiment(1)

        assert calls == ["register", "submit"]

        assert not (
            directory / "collection-intent.json"
        ).exists()

        failure = json.loads(
            (
                directory / "experiment-failure.json"
            ).read_text()
        )

        assert failure["pilot_accepted"] is False
        assert failure["automatic_retry"] is False

    else:

        runner.run_experiment(1)

        assert calls == [
            "register",
            "submit",
            "collect",
        ]

        quality = cc.validate_completed(
            directory,
            runner.campaign_slot(1),
        )

        assert quality["pilot_accepted"] is True

        assert len(quality["checks"]) == 30

        assert all(quality["checks"].values())

        assert quality["iterations"] == (
            computation["iterations"]
        )

        assert quality["measurement_id"] == (
            measurement["measurement_id"]
        )

        assert not (
            directory / "experiment-failure.json"
        ).exists()
