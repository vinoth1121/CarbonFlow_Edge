
"""Tests for predefined CarbonFlow execution profiles."""

from copy import deepcopy
from uuid import uuid4

import pytest

from backend.app.services.foreground_benchmark import (
    BENCHMARK_VERSION,
    build_foreground_benchmark_script,
)

from backend.app.services.kubernetes_jobs import (
    build_job_name,
    build_smoke_job,
    build_energy_benchmark_job,
    build_profile_job,
    verify_existing_smoke_job,
    SMOKE_PROFILE,
    ENERGY_BENCHMARK_PROFILE,
    BENCHMARK_VERSION_LABEL,
)


WORKLOAD_ID = str(uuid4())


def get_container(job):
    return job["spec"]["template"]["spec"]["containers"][0]


def observed_job(definition):
    result = deepcopy(definition)
    result["metadata"]["uid"] = str(uuid4())
    return result


def test_smoke_profile_unchanged():

    original = build_smoke_job(WORKLOAD_ID)

    result = build_profile_job(
        WORKLOAD_ID,
        profile=SMOKE_PROFILE,
    )

    assert result == original
    assert "sleep 5" in get_container(result)["args"][0]

    assert BENCHMARK_VERSION_LABEL not in (
        result["metadata"]["labels"]
    )


def test_benchmark_resources():

    job = build_profile_job(
        WORKLOAD_ID,
        profile=ENERGY_BENCHMARK_PROFILE,
    )

    container = get_container(job)

    assert container["name"] == "energy-benchmark"

    assert container["resources"]["requests"] == {
        "cpu": "250m",
        "memory": "64Mi",
    }

    assert container["resources"]["limits"] == {
        "cpu": "500m",
        "memory": "128Mi",
    }

    assert container["args"] == [
        build_foreground_benchmark_script(120)
    ]

    assert job["spec"]["backoffLimit"] == 0
    assert job["spec"]["activeDeadlineSeconds"] == 180


def test_benchmark_identity():

    job = build_energy_benchmark_job(WORKLOAD_ID)

    assert job["metadata"]["name"] == (
        build_job_name(WORKLOAD_ID)
    )

    labels = job["metadata"]["labels"]

    assert labels["carbonflow-workload-id"] == WORKLOAD_ID

    assert labels["carbonflow-profile"] == (
        ENERGY_BENCHMARK_PROFILE
    )

    assert labels[BENCHMARK_VERSION_LABEL] == (
        BENCHMARK_VERSION
    )

    assert job["spec"]["template"]["metadata"][
        "labels"
    ] == labels


def test_benchmark_security():

    job = build_energy_benchmark_job(WORKLOAD_ID)

    spec = job["spec"]["template"]["spec"]

    assert spec["automountServiceAccountToken"] is False
    assert spec["restartPolicy"] == "Never"

    assert spec["serviceAccountName"] == (
        "carbonflow-workload"
    )

    assert spec["securityContext"]["runAsNonRoot"] is True

    assert spec["securityContext"]["runAsUser"] == 10001
    assert spec["securityContext"]["runAsGroup"] == 10001

    assert spec["securityContext"]["seccompProfile"] == {
        "type": "RuntimeDefault"
    }

    security = get_container(job)["securityContext"]

    assert security["allowPrivilegeEscalation"] is False
    assert security["readOnlyRootFilesystem"] is True
    assert security["capabilities"]["drop"] == ["ALL"]


def test_benchmark_attempt_identity():

    job = build_energy_benchmark_job(
        WORKLOAD_ID,
        attempt=2,
    )

    assert job["metadata"]["name"] == (
        build_job_name(WORKLOAD_ID, 2)
    )

    assert job["metadata"]["name"].endswith("-a2")


def test_unsupported_profile():

    with pytest.raises(ValueError):
        build_profile_job(
            WORKLOAD_ID,
            profile="unknown-profile",
        )


def test_profiles_are_independent():

    benchmark = build_energy_benchmark_job(WORKLOAD_ID)

    get_container(benchmark)["resources"][
        "limits"
    ]["cpu"] = "900m"

    fresh = build_energy_benchmark_job(WORKLOAD_ID)

    assert get_container(fresh)["resources"][
        "limits"
    ]["cpu"] == "500m"

    smoke = build_smoke_job(WORKLOAD_ID)

    assert get_container(smoke)["resources"][
        "limits"
    ]["cpu"] == "250m"


# ==================================================
# FOREGROUND V2 RECOVERY VERIFICATION
# ==================================================

def test_matching_v2_job_accepted():

    expected = build_energy_benchmark_job(WORKLOAD_ID)

    actual = observed_job(expected)

    verify_existing_smoke_job(
        actual,
        expected,
    )


def test_legacy_unversioned_job_rejected():

    expected = build_energy_benchmark_job(WORKLOAD_ID)

    actual = observed_job(expected)

    del actual["metadata"]["labels"][
        BENCHMARK_VERSION_LABEL
    ]

    del actual["spec"]["template"]["metadata"]["labels"][
        BENCHMARK_VERSION_LABEL
    ]

    with pytest.raises(ValueError):
        verify_existing_smoke_job(
            actual,
            expected,
        )


def test_wrong_pod_benchmark_version_rejected():

    expected = build_energy_benchmark_job(WORKLOAD_ID)

    actual = observed_job(expected)

    actual["spec"]["template"]["metadata"]["labels"][
        BENCHMARK_VERSION_LABEL
    ] = "legacy-v1"

    with pytest.raises(ValueError):
        verify_existing_smoke_job(
            actual,
            expected,
        )


def test_modified_benchmark_command_rejected():

    expected = build_energy_benchmark_job(WORKLOAD_ID)

    actual = observed_job(expected)

    get_container(actual)["args"] = [
        "echo 'Unexpected benchmark command'"
    ]

    with pytest.raises(ValueError):
        verify_existing_smoke_job(
            actual,
            expected,
        )
