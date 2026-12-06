
"""
CarbonFlow-Edge Energy API integration tests.

Production MySQL and Kubernetes resources are not modified.

The API uses the real persistence service with isolated
SQLite storage and mocked execution and telemetry services.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from fastapi.testclient import TestClient

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.main import app

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun
from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.api.routes import energy
from backend.app.services import energy_persistence


# ==================================================
# 1. ISOLATED TEST ENVIRONMENT
# ==================================================

@pytest.fixture
def environment(monkeypatch):

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={
            "check_same_thread": False,
        },
        poolclass=StaticPool,
    )

    Workload.__table__.create(engine)
    WorkloadRun.__table__.create(engine)
    WorkloadEnergyMeasurement.__table__.create(engine)

    Session = sessionmaker(bind=engine)

    workload_id = str(uuid4())
    run_id = str(uuid4())
    job_uid = str(uuid4())
    pod_uid = str(uuid4())

    job_name = f"carbonflow-{workload_id}"
    pod_name = f"{job_name}-test"

    started_at = datetime(
        2026, 11, 24,
        12, 0, 0,
        tzinfo=timezone.utc,
    )

    finished_at = datetime(
        2026, 11, 24,
        12, 2, 0,
        tzinfo=timezone.utc,
    )

    with Session() as db:

        workload = Workload(
            id=workload_id,
            name="Energy API Test",
            criticality="flexible",
            status="succeeded",
            cpu_millicores=250,
            memory_mib=64,
            allow_delay=False,
            created_at=started_at.replace(
                tzinfo=None
            ),
        )

        db.add(workload)
        db.flush()

        run = WorkloadRun(
            id=run_id,
            workload_id=workload_id,
            attempt=1,
            execution_profile="energy-benchmark",
            namespace="carbonflow-jobs",
            job_name=job_name,
            kubernetes_uid=job_uid,
            status="succeeded",
            submitted_at=started_at.replace(
                tzinfo=None
            ),
            started_at=started_at.replace(
                tzinfo=None
            ),
            finished_at=finished_at.replace(
                tzinfo=None
            ),
        )

        db.add(run)
        db.commit()

    identity = SimpleNamespace(
        job_uid=job_uid,
        job_name=job_name,
        pod_uid=pod_uid,
        pod_name=pod_name,
        namespace="carbonflow-jobs",
        node_name="test-node",
        container_name="energy-benchmark",
        phase="Succeeded",
        exit_code=0,
        started_at=started_at,
        finished_at=finished_at,
    )

    report = {
        "source": "Kepler / Intel RAPL",
        "pod_uid": pod_uid,
        "pod_name": pod_name,
        "namespace": "carbonflow-jobs",
        "node": "test-node",

        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),

        "method": "observed_counter_delta",
        "energy_zone": "package",
        "energy_scope": "attributed_cpu_package",

        "execution_duration_seconds": 120.0,
        "observed_duration_seconds": 105.0,

        "sample_count": 8,
        "coverage_percent": 87.5,

        "largest_sample_gap_seconds": 15.0,
        "unobserved_start_seconds": 12.406,
        "unobserved_end_seconds": 2.594,

        "first_counter_joules": 4.969708,
        "last_counter_joules": 45.034632,

        "observed_energy_joules": 40.064924,
        "observed_average_power_watts": 0.381571,

        "counter_resets": 0,
        "extrapolated": False,
    }

    lookup = Mock(return_value=identity)
    telemetry = Mock(return_value=report)

    monkeypatch.setattr(
        energy,
        "SessionLocal",
        Session,
    )

    monkeypatch.setattr(
        energy_persistence,
        "SessionLocal",
        Session,
    )

    monkeypatch.setattr(
        energy_persistence,
        "get_verified_run_pod",
        lookup,
    )

    monkeypatch.setattr(
        energy_persistence,
        "get_pod_energy",
        telemetry,
    )

    try:
        with TestClient(app) as client:

            yield SimpleNamespace(
                client=client,
                Session=Session,
                workload_id=workload_id,
                run_id=run_id,
                identity=identity,
                report=report,
                lookup=lookup,
                telemetry=telemetry,
            )

    finally:
        engine.dispose()


# ==================================================
# 2. TEST HELPERS
# ==================================================

def run_path(environment):

    return (
        "/api/v1/energy/runs/"
        f"{environment.run_id}"
    )


def workload_path(environment):

    return (
        "/api/v1/energy/workloads/"
        f"{environment.workload_id}"
    )


def measurement_count(environment):

    with environment.Session() as db:

        return db.scalar(
            select(func.count()).select_from(
                WorkloadEnergyMeasurement
            )
        )


def collect_measurement(environment):

    response = environment.client.post(
        run_path(environment) + "/collect"
    )

    assert response.status_code == 200

    return response.json()


# ==================================================
# 3. ROUTER REGISTRATION
# ==================================================

def test_energy_router_registered(environment):

    response = environment.client.get(
        "/openapi.json"
    )

    assert response.status_code == 200

    paths = response.json()["paths"]

    assert "post" in paths[
        "/api/v1/energy/runs/{run_id}/collect"
    ]

    assert "get" in paths[
        "/api/v1/energy/runs/{run_id}"
    ]

    assert "get" in paths[
        "/api/v1/energy/workloads/{workload_id}"
    ]

    assert "/api/v1/health" in paths

    assert "/api/v1/metrics/energy" in paths


# ==================================================
# 4. COLLECTION AND IDEMPOTENCY
# ==================================================

def test_collect_and_reuse_energy(environment):

    assert measurement_count(environment) == 0

    first = collect_measurement(environment)

    assert first["persisted"] is True
    assert first["created"] is True

    assert first["reused_measurement"] is False
    assert first["reused_existing"] is False

    assert first["observed_energy_joules"] == (
        "40.064924"
    )

    assert first["coverage_percent"] == "87.5"

    assert measurement_count(environment) == 1

    second = collect_measurement(environment)

    assert second["persisted"] is True
    assert second["created"] is False

    assert second["reused_measurement"] is True
    assert second["reused_existing"] is True

    assert first["measurement_id"] == (
        second["measurement_id"]
    )

    assert first["observed_energy_joules"] == (
        second["observed_energy_joules"]
    )

    assert measurement_count(environment) == 1

    environment.lookup.assert_called_once()
    environment.telemetry.assert_called_once()


# ==================================================
# 5. MISSING STORED MEASUREMENT
# ==================================================

def test_missing_stored_measurement(environment):

    response = environment.client.get(
        run_path(environment)
    )

    assert response.status_code == 404

    assert measurement_count(environment) == 0

    environment.lookup.assert_not_called()
    environment.telemetry.assert_not_called()


# ==================================================
# 6. READ-ONLY ENERGY RETRIEVAL
# ==================================================

def test_get_stored_energy(environment):

    collected = collect_measurement(environment)

    environment.lookup.side_effect = RuntimeError(
        "Kubernetes unavailable"
    )

    environment.telemetry.side_effect = RuntimeError(
        "Prometheus unavailable"
    )

    response = environment.client.get(
        run_path(environment)
    )

    assert response.status_code == 200

    data = response.json()

    assert data["measurement_id"] == (
        collected["measurement_id"]
    )

    assert data["workload_run_id"] == (
        environment.run_id
    )

    assert data["observed_energy_joules"] == (
        "40.064924"
    )

    assert data["observed_average_power_watts"] == (
        "0.381571"
    )

    assert data["coverage_percent"] == "87.5"

    assert data["execution_duration_seconds"] == (
        "120"
    )

    assert data["observed_duration_seconds"] == (
        "105"
    )

    assert data["sample_count"] == 8
    assert data["extrapolated"] is False

    assert data["started_at"] in (
        "2026-11-24T12:00:00Z",
        "2026-11-24T12:00:00+00:00",
    )

    assert measurement_count(environment) == 1

    environment.lookup.assert_called_once()
    environment.telemetry.assert_called_once()


# ==================================================
# 7. WORKLOAD ENERGY HISTORY
# ==================================================

def test_workload_energy_history(environment):

    collected = collect_measurement(environment)

    response = environment.client.get(
        workload_path(environment),
        params={
            "limit": 1,
            "offset": 0,
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["workload_id"] == (
        environment.workload_id
    )

    assert data["total"] == 1
    assert data["limit"] == 1
    assert data["offset"] == 0

    assert len(data["measurements"]) == 1

    assert data["measurements"][0][
        "measurement_id"
    ] == collected["measurement_id"]

    paginated = environment.client.get(
        workload_path(environment),
        params={
            "limit": 1,
            "offset": 1,
        },
    )

    assert paginated.status_code == 200

    assert paginated.json()["total"] == 1
    assert paginated.json()["measurements"] == []

    assert measurement_count(environment) == 1

    environment.telemetry.assert_called_once()


def test_empty_workload_energy_history(environment):

    response = environment.client.get(
        workload_path(environment)
    )

    assert response.status_code == 200

    data = response.json()

    assert data["total"] == 0
    assert data["measurements"] == []

    environment.lookup.assert_not_called()
    environment.telemetry.assert_not_called()


# ==================================================
# 8. UNKNOWN IDENTIFIERS
# ==================================================

@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/runs/{id}/collect"),
        ("GET", "/runs/{id}"),
        ("GET", "/workloads/{id}"),
    ],
)
def test_unknown_identifiers(
    environment,
    method,
    path,
):

    unknown_id = str(uuid4())

    response = environment.client.request(
        method,
        "/api/v1/energy"
        + path.format(id=unknown_id),
    )

    assert response.status_code == 404

    assert measurement_count(environment) == 0

    environment.lookup.assert_not_called()
    environment.telemetry.assert_not_called()


# ==================================================
# 9. INVALID UUID VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/runs/not-a-uuid/collect"),
        ("GET", "/runs/not-a-uuid"),
        ("GET", "/workloads/not-a-uuid"),
    ],
)
def test_invalid_uuid(
    environment,
    method,
    path,
):

    response = environment.client.request(
        method,
        "/api/v1/energy" + path,
    )

    assert response.status_code == 422

    assert measurement_count(environment) == 0

    environment.lookup.assert_not_called()
    environment.telemetry.assert_not_called()


# ==================================================
# 10. PAGINATION VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "params",
    [
        {"limit": 101},
        {"offset": -1},
    ],
)
def test_invalid_pagination(
    environment,
    params,
):

    response = environment.client.get(
        workload_path(environment),
        params=params,
    )

    assert response.status_code == 422


# ==================================================
# 11. INELIGIBLE EXECUTION
# ==================================================

def test_reject_running_execution(environment):

    with environment.Session() as db:

        run = db.get(
            WorkloadRun,
            environment.run_id,
        )

        run.status = "running"

        db.commit()

    response = environment.client.post(
        run_path(environment) + "/collect"
    )

    assert response.status_code == 409

    assert measurement_count(environment) == 0

    environment.lookup.assert_not_called()
    environment.telemetry.assert_not_called()


# ==================================================
# 12. TELEMETRY FAILURE
# ==================================================

def test_telemetry_unavailable(environment):

    environment.telemetry.side_effect = RuntimeError(
        "Prometheus unavailable"
    )

    response = environment.client.post(
        run_path(environment) + "/collect"
    )

    assert response.status_code == 503

    assert measurement_count(environment) == 0

    assert "detail" in response.json()

    environment.telemetry.assert_called_once()
