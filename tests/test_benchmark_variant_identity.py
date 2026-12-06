from copy import deepcopy
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import sessionmaker

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.services import execution_lookup
from backend.app.services import energy_persistence

from backend.app.services.kubernetes_jobs import (
    build_profile_job,
)

from backend.app.services.submission_intent import (
    WORKLOAD_PROFILES,
)

from backend.app.services.benchmark_resource_profiles import (
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


NEW_PROFILES = (
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


@pytest.fixture(params=NEW_PROFILES)
def environment(request, monkeypatch):

    profile = request.param

    workload_id = str(uuid4())

    run_id = str(uuid4())

    job_uid = str(uuid4())

    pod_uid = str(uuid4())

    namespace = "carbonflow-jobs"

    started = datetime(
        2026, 11, 28,
        tzinfo=timezone.utc,
    )

    finished = started + timedelta(seconds=120)

    # 1. Construct a deterministic benchmark Job.

    job = build_profile_job(
        workload_id,
        profile=profile,
    )

    job_name = job["metadata"]["name"]

    job["metadata"]["uid"] = job_uid

    job["status"] = {
        "conditions": [
            {
                "type": "Complete",
                "status": "True",
            }
        ]
    }

    template = job["spec"]["template"]

    # 2. Construct the corresponding successful Pod.

    pod_name = f"{job_name}-test"

    pod = {
        "metadata": {
            "uid": pod_uid,
            "name": pod_name,
            "namespace": namespace,
            "labels": deepcopy(
                template["metadata"]["labels"]
            ),
            "ownerReferences": [
                {
                    "apiVersion": "batch/v1",
                    "kind": "Job",
                    "name": job_name,
                    "uid": job_uid,
                    "controller": True,
                }
            ],
        },

        "spec": deepcopy(
            template["spec"]
        ),

        "status": {
            "phase": "Succeeded",

            "containerStatuses": [
                {
                    "name": "energy-benchmark",
                    "restartCount": 0,

                    "state": {
                        "terminated": {
                            "exitCode": 0,

                            "startedAt": started.isoformat(),

                            "finishedAt": finished.isoformat(),
                        },
                    },
                }
            ],
        },
    }

    pod["spec"]["nodeName"] = "synthetic-test-node"

    # 3. Configure mocked Kubernetes responses.

    batch_api = Mock()

    core_api = Mock()

    batch_api.read_namespaced_job.return_value = job

    batch_api.api_client.sanitize_for_serialization.side_effect = (
        lambda obj: obj
    )

    core_api.list_namespaced_pod.return_value = {
        "metadata": {},
        "items": [pod],
    }

    monkeypatch.setattr(
        execution_lookup,
        "get_kubernetes_client",
        lambda: batch_api,
    )

    monkeypatch.setattr(
        execution_lookup.client,
        "CoreV1Api",
        lambda api_client: core_api,
    )

    # 4. Create an isolated application database.

    engine = create_engine("sqlite:///:memory:")

    Workload.__table__.create(engine)

    WorkloadRun.__table__.create(engine)

    WorkloadEnergyMeasurement.__table__.create(engine)

    sessions = sessionmaker(bind=engine)

    registration = WORKLOAD_PROFILES[profile]

    with sessions() as db:

        db.add(
            Workload(
                id=workload_id,
                name=registration["name"],
                criticality=registration["criticality"],
                cpu_millicores=registration["cpu"],
                memory_mib=registration["memory"],
                allow_delay=False,
                status="succeeded",
                created_at=started.replace(tzinfo=None),
            )
        )

        db.flush()

        db.add(
            WorkloadRun(
                id=run_id,
                workload_id=workload_id,
                attempt=1,
                execution_profile=profile,
                namespace=namespace,
                job_name=job_name,
                kubernetes_uid=job_uid,
                status="succeeded",
                submitted_at=started.replace(tzinfo=None),
                started_at=started.replace(tzinfo=None),
                finished_at=finished.replace(tzinfo=None),
            )
        )

        db.commit()

    # 5. Construct internally consistent synthetic telemetry.

    report = {
        "source": "Kepler / Intel RAPL",
        "method": "observed_counter_delta",
        "energy_scope": "attributed_cpu_package",
        "energy_zone": "package",
        "pod_uid": pod_uid,
        "pod_name": pod_name,
        "namespace": namespace,
        "node": "synthetic-test-node",
        "started_at": started.isoformat(),
        "finished_at": finished.isoformat(),
        "execution_duration_seconds": "120",
        "observed_duration_seconds": "115",
        "sample_count": 24,
        "coverage_percent": "95.83",
        "largest_sample_gap_seconds": "5",
        "unobserved_start_seconds": "2",
        "unobserved_end_seconds": "3",
        "first_counter_joules": "100",
        "last_counter_joules": "146",
        "observed_energy_joules": "46",
        "observed_average_power_watts": "0.4",
        "counter_resets": 0,
        "extrapolated": False,
    }

    telemetry = Mock(return_value=report)

    monkeypatch.setattr(
        energy_persistence,
        "SessionLocal",
        sessions,
    )

    monkeypatch.setattr(
        energy_persistence,
        "get_pod_energy",
        telemetry,
    )

    # The actual execution lookup function is not mocked.

    try:

        yield SimpleNamespace(
            profile=profile,
            workload_id=workload_id,
            run_id=run_id,
            job_uid=job_uid,
            pod_uid=pod_uid,
            job=job,
            pod=pod,
            batch_api=batch_api,
            core_api=core_api,
            telemetry=telemetry,
            sessions=sessions,
        )

    finally:

        engine.dispose()


def measurement_count(environment):

    with environment.sessions() as db:

        return db.scalar(
            select(func.count())
            .select_from(WorkloadEnergyMeasurement)
        )


def test_profile_verified_energy_persistence(environment):

    first = energy_persistence.collect_run_energy(
        environment.run_id
    )

    assert first["persisted"] is True

    assert first["created"] is True

    assert first["reused_measurement"] is False

    assert first["pod_uid"] == environment.pod_uid

    assert first["observed_energy_joules"] == "46"

    assert first["energy_scope"] == (
        "attributed_cpu_package"
    )

    assert measurement_count(environment) == 1

    second = energy_persistence.collect_run_energy(
        environment.run_id
    )

    assert second["reused_measurement"] is True

    assert second["created"] is False

    assert second["measurement_id"] == (
        first["measurement_id"]
    )

    assert measurement_count(environment) == 1

    environment.telemetry.assert_called_once()

    environment.batch_api.read_namespaced_job.assert_called_once()

    environment.batch_api.api_client.close.assert_called_once()

    with environment.sessions() as db:

        run = db.get(
            WorkloadRun,
            environment.run_id,
        )

        assert run.execution_profile == (
            environment.profile
        )

        assert run.status == "succeeded"


TAMPER_CASES = (
    (
        "job",
        ("metadata", "labels", "carbonflow-profile"),
        "energy-benchmark",
    ),
    (
        "job",
        (
            "spec", "template", "metadata",
            "labels", "carbonflow-profile",
        ),
        "energy-benchmark",
    ),
    (
        "job",
        (
            "spec", "template", "spec",
            "containers", 0, "resources",
            "limits", "cpu",
        ),
        "2000m",
    ),
    (
        "pod",
        ("metadata", "labels", "carbonflow-profile"),
        "energy-benchmark",
    ),
    (
        "pod",
        (
            "metadata", "labels",
            "carbonflow-benchmark-version",
        ),
        "incorrect-version",
    ),
    (
        "pod",
        (
            "spec", "containers", 0,
            "resources", "limits", "cpu",
        ),
        "2000m",
    ),
    (
        "pod",
        (
            "spec", "containers", 0,
            "resources", "limits", "memory",
        ),
        "256Mi",
    ),
    (
        "pod",
        (
            "spec", "containers", 0, "args",
        ),
        ["echo unexpected-command"],
    ),
    (
        "pod",
        (
            "metadata", "ownerReferences", 0, "uid",
        ),
        "unrelated-job-uid",
    ),
    (
        "pod",
        (
            "status", "containerStatuses", 0,
            "restartCount",
        ),
        1,
    ),
)


@pytest.mark.parametrize(
    "object_name,path,value",
    TAMPER_CASES,
)
def test_inconsistent_execution_blocks_energy_collection(
    environment,
    object_name,
    path,
    value,
):

    target = getattr(
        environment,
        object_name,
    )

    for key in path[:-1]:

        target = target[key]

    target[path[-1]] = value

    with pytest.raises(ValueError):

        energy_persistence.collect_run_energy(
            environment.run_id
        )

    environment.telemetry.assert_not_called()

    assert measurement_count(environment) == 0

    environment.batch_api.api_client.close.assert_called_once()
