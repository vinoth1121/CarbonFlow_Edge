from dataclasses import FrozenInstanceError, replace
from uuid import uuid4

import pytest

from backend.app.services.benchmark_resource_profiles import (
    BASELINE_ENERGY_PROFILE,
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
    BENCHMARK_RESOURCE_PROFILES,
    get_benchmark_resource_profile,
    is_benchmark_resource_profile,
    list_benchmark_resource_profiles,
)

from backend.app.services.kubernetes_jobs import (
    build_energy_benchmark_job,
)


@pytest.mark.parametrize(
    ("profile_id", "expected_limit"),
    [
        (CPU250_ENERGY_PROFILE, 250),
        (BASELINE_ENERGY_PROFILE, 500),
        (CPU1000_ENERGY_PROFILE, 1000),
    ],
)
def test_registered_profile_configuration(
    profile_id,
    expected_limit,
):

    profile = get_benchmark_resource_profile(
        profile_id
    )

    assert profile.profile_id == profile_id

    assert profile.cpu_request_millicores == 250

    assert profile.cpu_limit_millicores == expected_limit

    assert profile.memory_request_mib == 64

    assert profile.memory_limit_mib == 128

    assert profile.duration_seconds == 120

    assert profile.kubernetes_resources() == {
        "requests": {
            "cpu": "250m",
            "memory": "64Mi",
        },
        "limits": {
            "cpu": f"{expected_limit}m",
            "memory": "128Mi",
        },
    }


def test_existing_baseline_compatibility():

    job = build_energy_benchmark_job(
        str(uuid4())
    )

    container = job[
        "spec"
    ]["template"]["spec"]["containers"][0]

    profile = get_benchmark_resource_profile(
        BASELINE_ENERGY_PROFILE
    )

    assert container["resources"] == (
        profile.kubernetes_resources()
    )

    assert job["metadata"]["labels"][
        "carbonflow-profile"
    ] == BASELINE_ENERGY_PROFILE

    assert job["metadata"]["labels"][
        "carbonflow-benchmark-version"
    ] == "foreground-v2"


@pytest.mark.parametrize(
    "profile_id",
    [
        "",
        "unknown-profile",
        "smoke",
        "energy-benchmark-cpu2000",
        "ENERGY-BENCHMARK",
        None,
        True,
        500,
        [],
        {},
    ],
)
def test_unknown_profile_rejected(profile_id):

    assert not is_benchmark_resource_profile(
        profile_id
    )

    with pytest.raises(ValueError):

        get_benchmark_resource_profile(
            profile_id
        )


@pytest.mark.parametrize(
    "profile_id",
    [
        CPU250_ENERGY_PROFILE,
        BASELINE_ENERGY_PROFILE,
        CPU1000_ENERGY_PROFILE,
    ],
)
def test_profile_recognition(profile_id):

    assert is_benchmark_resource_profile(
        profile_id
    )


def test_profile_is_immutable():

    profile = get_benchmark_resource_profile(
        BASELINE_ENERGY_PROFILE
    )

    with pytest.raises(FrozenInstanceError):

        profile.cpu_limit_millicores = 1000


def test_registry_is_immutable():

    with pytest.raises(TypeError):

        BENCHMARK_RESOURCE_PROFILES["invalid"] = (
            get_benchmark_resource_profile(
                BASELINE_ENERGY_PROFILE
            )
        )


def test_resource_dictionary_is_independent():

    profile = get_benchmark_resource_profile(
        BASELINE_ENERGY_PROFILE
    )

    resources = profile.kubernetes_resources()

    resources["limits"]["cpu"] = "9999m"

    assert profile.kubernetes_resources()[
        "limits"
    ]["cpu"] == "500m"


def test_resource_generation_is_deterministic():

    profile = get_benchmark_resource_profile(
        CPU1000_ENERGY_PROFILE
    )

    first = profile.kubernetes_resources()
    second = profile.kubernetes_resources()

    assert first == second
    assert first is not second
    assert first["limits"] is not second["limits"]


def test_profile_inventory():

    profiles = list_benchmark_resource_profiles()

    assert isinstance(profiles, tuple)

    assert len(profiles) == 3

    assert {
        profile.profile_id
        for profile in profiles
    } == {
        CPU250_ENERGY_PROFILE,
        BASELINE_ENERGY_PROFILE,
        CPU1000_ENERGY_PROFILE,
    }

    assert {
        profile.cpu_limit_millicores
        for profile in profiles
    } == {250, 500, 1000}


@pytest.mark.parametrize(
    "changes",
    [
        {"profile_id": ""},
        {"cpu_request_millicores": 0},
        {"cpu_request_millicores": True},
        {"cpu_request_millicores": 250.0},
        {"cpu_request_millicores": 750},
        {"cpu_limit_millicores": -1},
        {"cpu_limit_millicores": 2000},
        {"memory_request_mib": 0},
        {"memory_request_mib": 256},
        {"memory_limit_mib": 256},
        {"duration_seconds": 0},
        {"duration_seconds": 60},
        {"duration_seconds": 180},
        {"duration_seconds": True},
    ],
)
def test_invalid_configuration_rejected(changes):

    baseline = get_benchmark_resource_profile(
        BASELINE_ENERGY_PROFILE
    )

    with pytest.raises(ValueError):

        replace(baseline, **changes)
