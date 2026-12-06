from datetime import datetime, timezone, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from backend.app.services import energy_persistence
from backend.app.services import workload_carbon

from backend.app.services.benchmark_resource_profiles import (
    BASELINE_ENERGY_PROFILE,
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


PROFILES = (
    CPU250_ENERGY_PROFILE,
    BASELINE_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)

INVALID_PROFILES = (
    "smoke",
    "",
    "energy-benchmark-cpu2000",
    "unknown",
    None,
    True,
    [],
    {},
)


def make_run(profile, **changes):

    workload_id = str(uuid4())

    values = {
        "id": str(uuid4()),
        "workload_id": workload_id,
        "attempt": 1,
        "execution_profile": profile,
        "status": "succeeded",
        "namespace": "carbonflow-jobs",
        "job_name": f"carbonflow-{workload_id}",
        "kubernetes_uid": str(uuid4()),
    }

    values.update(changes)

    return SimpleNamespace(**values)


@pytest.mark.parametrize("profile", PROFILES)
def test_energy_profile_accepted(profile):

    run = make_run(profile)

    energy_persistence.validate_run(run)


@pytest.mark.parametrize("profile", PROFILES)
def test_carbon_profile_accepted(profile):

    run = make_run(profile)

    workload_carbon.validate_execution(run)


@pytest.mark.parametrize("profile", INVALID_PROFILES)
def test_energy_profile_rejected(profile):

    run = make_run(profile)

    with pytest.raises(
        energy_persistence.EnergyPersistenceError,
        match="not an energy benchmark",
    ):

        energy_persistence.validate_run(run)


@pytest.mark.parametrize("profile", INVALID_PROFILES)
def test_carbon_profile_rejected(profile):

    run = make_run(profile)

    with pytest.raises(
        workload_carbon.WorkloadCarbonError,
        match="not an energy benchmark",
    ):

        workload_carbon.validate_execution(run)


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize(
    "status",
    [
        "unknown",
        "queued",
        "running",
        "failed",
        "cancelled",
    ],
)
def test_unsuccessful_execution_rejected(
    profile,
    status,
):

    run = make_run(
        profile,
        status=status,
    )

    with pytest.raises(
        energy_persistence.EnergyPersistenceError
    ):

        energy_persistence.validate_run(run)

    with pytest.raises(
        workload_carbon.WorkloadCarbonError
    ):

        workload_carbon.validate_execution(run)


@pytest.mark.parametrize("profile", PROFILES)
def test_missing_job_uid_rejected(profile):

    run = make_run(
        profile,
        kubernetes_uid=None,
    )

    with pytest.raises(
        energy_persistence.EnergyPersistenceError
    ):

        energy_persistence.validate_run(run)

    with pytest.raises(
        workload_carbon.WorkloadCarbonError
    ):

        workload_carbon.validate_execution(run)


@pytest.mark.parametrize("profile", PROFILES)
def test_wrong_namespace_rejected(profile):

    run = make_run(
        profile,
        namespace="default",
    )

    with pytest.raises(
        energy_persistence.EnergyPersistenceError
    ):

        energy_persistence.validate_run(run)

    with pytest.raises(
        workload_carbon.WorkloadCarbonError
    ):

        workload_carbon.validate_execution(run)


@pytest.mark.parametrize("profile", PROFILES)
def test_snapshot_preserves_exact_profile(profile):

    run = make_run(profile)

    snapshot = energy_persistence.snapshot_run(
        run
    )

    assert snapshot.execution_profile == profile

    assert snapshot.id == run.id

    assert snapshot.kubernetes_uid == (
        run.kubernetes_uid
    )


def make_identity_and_report():

    started = datetime(
        2026,
        11,
        28,
        tzinfo=timezone.utc,
    )

    finished = started + timedelta(seconds=120)

    identity = SimpleNamespace(
        pod_uid=str(uuid4()),
        pod_name="synthetic-test-pod",
        namespace="carbonflow-jobs",
        node_name="synthetic-test-node",
        container_name="energy-benchmark",
        phase="Succeeded",
        exit_code=0,
        started_at=started,
        finished_at=finished,
    )

    report = {
        "pod_uid": identity.pod_uid,
        "pod_name": identity.pod_name,
        "namespace": identity.namespace,
        "node": identity.node_name,
        "source": "Kepler / Intel RAPL",
        "method": "observed_counter_delta",
        "energy_scope": "attributed_cpu_package",
        "energy_zone": "package",
        "started_at": started.isoformat(),
        "finished_at": finished.isoformat(),
        "extrapolated": False,
        "counter_resets": 0,
        "execution_duration_seconds": "120",
        "observed_duration_seconds": "115",
        "coverage_percent": "95.83",
        "largest_sample_gap_seconds": "5",
        "observed_energy_joules": "46",
        "observed_average_power_watts": "0.4",
        "first_counter_joules": "100",
        "last_counter_joules": "146",
        "unobserved_start_seconds": "2",
        "unobserved_end_seconds": "3",
        "sample_count": 24,
    }

    return identity, report


def test_valid_energy_report_accepted():

    identity, report = make_identity_and_report()

    energy_persistence.validate_energy_report(
        identity,
        report,
    )


@pytest.mark.parametrize(
    "container_name",
    (
        CPU250_ENERGY_PROFILE,
        CPU1000_ENERGY_PROFILE,
        "carbonflow-test",
        "unknown",
    ),
)
def test_profile_is_not_container_identity(
    container_name,
):

    identity, report = make_identity_and_report()

    identity.container_name = container_name

    with pytest.raises(
        energy_persistence.EnergyPersistenceError,
        match="Unexpected benchmark container",
    ):

        energy_persistence.validate_energy_report(
            identity,
            report,
        )


@pytest.mark.parametrize(
    "changes",
    (
        {"extrapolated": True},
        {"counter_resets": 1},
        {"energy_scope": "whole_device"},
        {"coverage_percent": "50"},
        {"largest_sample_gap_seconds": "40"},
        {"sample_count": 2},
        {"observed_energy_joules": "999"},
        {"observed_average_power_watts": "10"},
        {"pod_uid": "different-pod"},
        {"source": "unverified-source"},
    ),
)
def test_measurement_quality_restrictions_preserved(
    changes,
):

    identity, report = make_identity_and_report()

    report.update(changes)

    with pytest.raises(
        energy_persistence.EnergyPersistenceError
    ):

        energy_persistence.validate_energy_report(
            identity,
            report,
        )


@pytest.mark.parametrize("profile", PROFILES)
def test_carbon_estimation_preserves_scope(
    monkeypatch,
    profile,
):

    run = make_run(profile)

    identity, report = make_identity_and_report()

    measurement = SimpleNamespace(
        id=str(uuid4()),
        workload_run_id=run.id,
        pod_uid=identity.pod_uid,
        pod_name=identity.pod_name,
        namespace=run.namespace,
        node_name=identity.node_name,
        source=report["source"],
        measurement_method=report["method"],
        energy_scope=report["energy_scope"],
        energy_zone=report["energy_zone"],
        coverage_percent=Decimal("95.83"),
        execution_duration_seconds=Decimal("120"),
        observed_duration_seconds=Decimal("115"),
        observed_energy_joules=Decimal("46"),
        sample_count=24,
        extrapolated=False,
        started_at=identity.started_at,
        finished_at=identity.finished_at,
    )

    database = Mock()

    database.get.return_value = run

    session = Mock()

    session.__enter__ = Mock(
        return_value=database
    )

    session.__exit__ = Mock(
        return_value=False
    )

    monkeypatch.setattr(
        workload_carbon,
        "SessionLocal",
        lambda: session,
    )

    finder = Mock(return_value=measurement)

    monkeypatch.setattr(
        workload_carbon,
        "find_existing_measurement",
        finder,
    )

    estimate = workload_carbon.estimate_run_carbon(
        run.id,
        Decimal("675"),
    )

    assert estimate.measurement_id == measurement.id

    assert estimate.workload_run_id == run.id

    assert estimate.energy_scope == (
        "attributed_cpu_package"
    )

    assert estimate.emissions_scope == (
        "observed_attributed_cpu_package"
    )

    assert estimate.grid_intensity_verified is False

    assert estimate.carbon_intensity_source == (
        "caller_supplied"
    )

    assert estimate.carbon_intensity_kind == (
        "hypothetical_scenario"
    )

    assert estimate.extrapolated is False

    assert estimate.coverage_percent == Decimal(
        "95.83"
    )

    finder.assert_called_once_with(
        database,
        run.id,
    )

    database.add.assert_not_called()

    database.commit.assert_not_called()

    database.flush.assert_not_called()
