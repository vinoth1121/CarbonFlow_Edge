from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock
from uuid import uuid4

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.routes import workloads
from backend.app.api.routes import energy

from backend.app.schemas.workload_run import (
    WorkloadRunRead,
)

from backend.app.services import energy_persistence

from backend.app.services.retry_intent import (
    reserve_smoke_retry,
)

from backend.app.services.submission_intent import (
    SubmissionIntentConflict,
)

from backend.app.services.benchmark_resource_profiles import (
    CPU250_ENERGY_PROFILE,
    BASELINE_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


FLAG = "CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS"

PROFILES = (
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


@pytest.fixture
def environment(monkeypatch):

    monkeypatch.delenv(FLAG, raising=False)

    db = Mock()

    executor = Mock(
        return_value={"submitted": True}
    )

    monkeypatch.setattr(
        workloads,
        "run_profile_workload",
        executor,
    )

    app = FastAPI()

    app.include_router(workloads.router)

    app.dependency_overrides[
        workloads.get_db
    ] = lambda: db

    with TestClient(app) as client:

        yield SimpleNamespace(
            client=client,
            db=db,
            executor=executor,
            workload_id=uuid4(),
        )


@pytest.mark.parametrize("profile", PROFILES)
def test_disabled_by_default(environment, profile):

    response = environment.client.post(
        f"/workloads/{environment.workload_id}"
        f"/run-{profile}"
    )

    assert response.status_code == 503

    environment.executor.assert_not_called()

    environment.db.commit.assert_not_called()

    environment.db.add.assert_not_called()


@pytest.mark.parametrize(
    "flag_value",
    ["0", "true", "yes", "", " 1"],
)
@pytest.mark.parametrize("profile", PROFILES)
def test_requires_exact_enable_flag(
    environment,
    monkeypatch,
    flag_value,
    profile,
):

    monkeypatch.setenv(FLAG, flag_value)

    response = environment.client.post(
        f"/workloads/{environment.workload_id}"
        f"/run-{profile}"
    )

    assert response.status_code == 503

    environment.executor.assert_not_called()


@pytest.mark.parametrize("profile", PROFILES)
def test_enabled_endpoint_dispatches_exact_profile(
    environment,
    monkeypatch,
    profile,
):

    monkeypatch.setenv(FLAG, "1")

    response = environment.client.post(
        f"/workloads/{environment.workload_id}"
        f"/run-{profile}"
    )

    assert response.status_code == 202

    environment.executor.assert_called_once_with(
        environment.workload_id,
        environment.db,
        profile=profile,
    )


def test_baseline_endpoint_remains_available(environment):

    response = environment.client.post(
        f"/workloads/{environment.workload_id}"
        "/run-energy-benchmark"
    )

    assert response.status_code == 202

    environment.executor.assert_called_once_with(
        environment.workload_id,
        environment.db,
        profile=BASELINE_ENERGY_PROFILE,
    )


def test_smoke_endpoint_remains_available(environment):

    response = environment.client.post(
        f"/workloads/{environment.workload_id}"
        "/run-smoke"
    )

    assert response.status_code == 202

    environment.executor.assert_called_once_with(
        environment.workload_id,
        environment.db,
        profile="smoke",
    )


@pytest.mark.parametrize("profile", PROFILES)
def test_invalid_workload_id_rejected(
    environment,
    profile,
):

    response = environment.client.post(
        f"/workloads/invalid-uuid/run-{profile}"
    )

    assert response.status_code == 422

    environment.executor.assert_not_called()


@pytest.mark.parametrize(
    "profile",
    (
        CPU250_ENERGY_PROFILE,
        BASELINE_ENERGY_PROFILE,
        CPU1000_ENERGY_PROFILE,
    ),
)
def test_non_smoke_execution_cannot_be_retried(profile):

    db = Mock()

    db.get.return_value = SimpleNamespace(
        name="CarbonFlow Smoke Test",
        criticality="flexible",
        cpu_millicores=100,
        memory_mib=64,
        allow_delay=False,
        status="failed",
    )

    db.scalars.return_value.first.return_value = (
        SimpleNamespace(
            execution_profile=profile,
        )
    )

    with pytest.raises(
        SubmissionIntentConflict,
        match="Only smoke-test executions",
    ):

        reserve_smoke_retry(
            db,
            str(uuid4()),
        )

    db.rollback.assert_called_once()

    db.add.assert_not_called()

    db.commit.assert_not_called()


@pytest.mark.parametrize(
    "profile",
    (
        "smoke",
        CPU250_ENERGY_PROFILE,
        BASELINE_ENERGY_PROFILE,
        CPU1000_ENERGY_PROFILE,
    ),
)
def test_history_exposes_persisted_profile(profile):

    run = SimpleNamespace(
        id=str(uuid4()),
        workload_id=str(uuid4()),
        attempt=1,
        execution_profile=profile,
        namespace="carbonflow-jobs",
        job_name="synthetic-test-job",
        kubernetes_uid=str(uuid4()),
        status="succeeded",
        submitted_at=datetime.now(timezone.utc),
        started_at=None,
        finished_at=None,
        last_observed_at=None,
        failure_reason=None,
    )

    response = WorkloadRunRead.model_validate(run)

    assert response.execution_profile == profile

    assert response.model_dump()[
        "execution_profile"
    ] == profile


@pytest.mark.parametrize("profile", PROFILES)
def test_identity_failure_blocks_energy_persistence(
    monkeypatch,
    profile,
):

    run = SimpleNamespace(
        id=str(uuid4()),
        workload_id=str(uuid4()),
        attempt=1,
        execution_profile=profile,
        status="succeeded",
        namespace="carbonflow-jobs",
        job_name="synthetic-test-job",
        kubernetes_uid=str(uuid4()),
    )

    db = Mock()

    db.get.return_value = run

    session = MagicMock()

    session.__enter__.return_value = db

    monkeypatch.setattr(
        energy_persistence,
        "SessionLocal",
        lambda: session,
    )

    monkeypatch.setattr(
        energy_persistence,
        "find_existing_measurement",
        Mock(return_value=None),
    )

    lookup = Mock(
        side_effect=ValueError(
            "Benchmark configuration mismatch"
        )
    )

    telemetry = Mock()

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

    with pytest.raises(
        energy_persistence.EnergyPersistenceError,
        match="identity verification failed",
    ):

        energy_persistence.collect_run_energy(run.id)

    telemetry.assert_not_called()

    db.add.assert_not_called()

    db.commit.assert_not_called()


def test_energy_identity_conflict_returns_http_409(
    monkeypatch,
):

    run_id = uuid4()

    session = MagicMock()

    db = session.__enter__.return_value

    db.get.return_value = SimpleNamespace(
        id=str(run_id)
    )

    monkeypatch.setattr(
        energy,
        "SessionLocal",
        lambda: session,
    )

    monkeypatch.setattr(
        energy,
        "collect_run_energy",
        Mock(
            side_effect=(
                energy_persistence.EnergyPersistenceError(
                    "Kubernetes execution identity verification failed."
                )
            )
        ),
    )

    app = FastAPI()

    app.include_router(energy.router)

    with TestClient(app) as client:

        response = client.post(
            f"/energy/runs/{run_id}/collect"
        )

    assert response.status_code == 409

    assert "identity verification failed" in (
        response.json()["detail"]
    )
