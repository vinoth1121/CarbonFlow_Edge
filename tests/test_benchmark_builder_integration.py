from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from kubernetes.client.rest import ApiException

from backend.app.services import kubernetes_jobs as jobs

from backend.app.services.benchmark_resource_profiles import (
    CPU250_ENERGY_PROFILE,
    BASELINE_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


PROFILES = (
    (CPU250_ENERGY_PROFILE, "250m"),
    (BASELINE_ENERGY_PROFILE, "500m"),
    (CPU1000_ENERGY_PROFILE, "1"),
)


def get_container(job):

    return job["spec"]["template"]["spec"]["containers"][0]


def get_observed_job(profile, workload_id):

    job = jobs.build_profile_job(
        workload_id,
        profile=profile,
    )

    job["metadata"]["uid"] = str(uuid4())

    return job


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_profile_job_resources(profile, limit):

    workload_id = str(uuid4())

    job = jobs.build_profile_job(
        workload_id,
        profile=profile,
    )

    assert job["metadata"]["name"] == (
        f"carbonflow-{workload_id}"
    )

    container = get_container(job)

    assert container["resources"] == {
        "requests": {
            "cpu": "250m",
            "memory": "64Mi",
        },
        "limits": {
            "cpu": limit,
            "memory": "128Mi",
        },
    }

    assert container["name"] == "energy-benchmark"


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_profile_job_labels(profile, limit):

    job = jobs.build_profile_job(
        str(uuid4()),
        profile=profile,
    )

    for metadata in (
        job["metadata"],
        job["spec"]["template"]["metadata"],
    ):

        assert metadata["labels"][
            "carbonflow-profile"
        ] == profile

        assert metadata["labels"][
            "carbonflow-benchmark-version"
        ] == "foreground-v2"


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_benchmark_security_preserved(profile, limit):

    job = jobs.build_profile_job(
        str(uuid4()),
        profile=profile,
    )

    pod = job["spec"]["template"]["spec"]

    container = get_container(job)

    assert pod["automountServiceAccountToken"] is False

    assert pod["restartPolicy"] == "Never"

    assert pod["serviceAccountName"] == (
        "carbonflow-workload"
    )

    assert pod["securityContext"] == {
        "runAsNonRoot": True,
        "runAsUser": 10001,
        "runAsGroup": 10001,
        "seccompProfile": {
            "type": "RuntimeDefault",
        },
    }

    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {
            "drop": ["ALL"],
        },
    }

    assert job["spec"]["backoffLimit"] == 0

    assert job["spec"]["activeDeadlineSeconds"] == 180

    assert job["spec"]["ttlSecondsAfterFinished"] == 3600


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_same_benchmark_script(profile, limit):

    workload_id = str(uuid4())

    baseline = jobs.build_energy_benchmark_job(
        workload_id
    )

    candidate = jobs.build_profile_job(
        workload_id,
        profile=profile,
    )

    assert get_container(candidate)["args"] == (
        get_container(baseline)["args"]
    )

    assert get_container(candidate)["image"] == (
        get_container(baseline)["image"]
    )


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_deterministic_profile_definition(profile, limit):

    workload_id = str(uuid4())

    first = jobs.build_profile_job(
        workload_id,
        profile=profile,
        attempt=2,
    )

    second = jobs.build_profile_job(
        workload_id,
        profile=profile,
        attempt=2,
    )

    assert first == second

    assert first is not second

    assert first["metadata"]["name"] == (
        f"carbonflow-{workload_id}-a2"
    )


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_matching_profile_recovery_verified(profile, limit):

    workload_id = str(uuid4())

    expected = jobs.build_profile_job(
        workload_id,
        profile=profile,
    )

    observed = get_observed_job(
        profile,
        workload_id,
    )

    jobs.verify_existing_smoke_job(
        observed,
        expected,
    )


@pytest.mark.parametrize(
    "observed_profile,expected_profile",
    [
        (CPU250_ENERGY_PROFILE, BASELINE_ENERGY_PROFILE),
        (CPU250_ENERGY_PROFILE, CPU1000_ENERGY_PROFILE),
        (BASELINE_ENERGY_PROFILE, CPU250_ENERGY_PROFILE),
        (BASELINE_ENERGY_PROFILE, CPU1000_ENERGY_PROFILE),
        (CPU1000_ENERGY_PROFILE, CPU250_ENERGY_PROFILE),
        (CPU1000_ENERGY_PROFILE, BASELINE_ENERGY_PROFILE),
    ],
)
def test_cross_profile_recovery_rejected(
    observed_profile,
    expected_profile,
):

    workload_id = str(uuid4())

    expected = jobs.build_profile_job(
        workload_id,
        profile=expected_profile,
    )

    observed = get_observed_job(
        observed_profile,
        workload_id,
    )

    with pytest.raises(ValueError):

        jobs.verify_existing_smoke_job(
            observed,
            expected,
        )


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_resource_tampering_rejected(profile, limit):

    workload_id = str(uuid4())

    expected = jobs.build_profile_job(
        workload_id,
        profile=profile,
    )

    observed = get_observed_job(
        profile,
        workload_id,
    )

    get_container(observed)["resources"]["limits"][
        "cpu"
    ] = "2000m"

    with pytest.raises(ValueError):

        jobs.verify_existing_smoke_job(
            observed,
            expected,
        )


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_profile_label_tampering_rejected(profile, limit):

    workload_id = str(uuid4())

    expected = jobs.build_profile_job(
        workload_id,
        profile=profile,
    )

    observed = get_observed_job(
        profile,
        workload_id,
    )

    observed["spec"]["template"]["metadata"]["labels"][
        "carbonflow-profile"
    ] = "invalid-profile"

    with pytest.raises(ValueError):

        jobs.verify_existing_smoke_job(
            observed,
            expected,
        )


def fake_batch_api(monkeypatch, workload_id):

    response = SimpleNamespace(
        metadata=SimpleNamespace(
            name=f"carbonflow-{workload_id}",
            namespace=jobs.NAMESPACE,
            uid=str(uuid4()),
        )
    )

    api = Mock()

    api.create_namespaced_job.return_value = response

    api.read_namespaced_job.return_value = response

    monkeypatch.setattr(
        jobs,
        "get_kubernetes_client",
        lambda: api,
    )

    verifier = Mock()

    monkeypatch.setattr(
        jobs,
        "verify_existing_smoke_job",
        verifier,
    )

    return api, verifier, response


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_dry_run_dispatch(
    monkeypatch,
    profile,
    limit,
):

    workload_id = str(uuid4())

    api, verifier, response = fake_batch_api(
        monkeypatch,
        workload_id,
    )

    result = jobs.submit_smoke_job(
        workload_id,
        profile=profile,
        dry_run=True,
    )

    assert result["submitted"] is False

    assert result["dry_run"] is True

    kwargs = api.create_namespaced_job.call_args.kwargs

    assert kwargs["dry_run"] == "All"

    assert kwargs["body"] == jobs.build_profile_job(
        workload_id,
        profile=profile,
    )

    verifier.assert_not_called()

    api.read_namespaced_job.assert_not_called()


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_real_submission_verifies_every_profile(
    monkeypatch,
    profile,
    limit,
):

    workload_id = str(uuid4())

    api, verifier, response = fake_batch_api(
        monkeypatch,
        workload_id,
    )

    result = jobs.submit_smoke_job(
        workload_id,
        profile=profile,
        dry_run=False,
    )

    expected = jobs.build_profile_job(
        workload_id,
        profile=profile,
    )

    verifier.assert_called_once_with(
        response,
        expected,
    )

    assert result["submitted"] is True

    assert result["recovered_existing"] is False

    api.create_namespaced_job.assert_called_once()

    api.read_namespaced_job.assert_not_called()


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_conflict_recovery_uses_exact_profile(
    monkeypatch,
    profile,
    limit,
):

    workload_id = str(uuid4())

    api, verifier, response = fake_batch_api(
        monkeypatch,
        workload_id,
    )

    api.create_namespaced_job.side_effect = ApiException(
        status=409,
    )

    result = jobs.submit_smoke_job(
        workload_id,
        profile=profile,
        dry_run=False,
    )

    verifier.assert_called_once_with(
        response,
        jobs.build_profile_job(
            workload_id,
            profile=profile,
        ),
    )

    assert result["recovered_existing"] is True

    api.create_namespaced_job.assert_called_once()

    api.read_namespaced_job.assert_called_once()


@pytest.mark.parametrize(
    "profile,limit",
    PROFILES,
)
def test_read_existing_profile_never_creates_job(
    monkeypatch,
    profile,
    limit,
):

    workload_id = str(uuid4())

    api, verifier, response = fake_batch_api(
        monkeypatch,
        workload_id,
    )

    result = jobs.read_existing_smoke_job(
        workload_id,
        profile=profile,
    )

    verifier.assert_called_once_with(
        response,
        jobs.build_profile_job(
            workload_id,
            profile=profile,
        ),
    )

    assert result["recovered_existing"] is True

    api.create_namespaced_job.assert_not_called()


@pytest.mark.parametrize(
    "profile",
    [
        "",
        "unknown",
        "energy-benchmark-cpu2000",
        None,
        True,
    ],
)
def test_invalid_profile_never_contacts_kubernetes(
    monkeypatch,
    profile,
):

    connection = Mock()

    monkeypatch.setattr(
        jobs,
        "get_kubernetes_client",
        connection,
    )

    with pytest.raises(ValueError):

        jobs.submit_smoke_job(
            str(uuid4()),
            profile=profile,
            dry_run=False,
        )

    connection.assert_not_called()


def test_smoke_definition_unchanged():

    workload_id = str(uuid4())

    assert jobs.build_profile_job(
        workload_id,
        profile="smoke",
    ) == jobs.build_smoke_job(
        workload_id
    )


def test_baseline_default_compatibility():

    workload_id = str(uuid4())

    assert jobs.build_energy_benchmark_job(
        workload_id
    ) == jobs.build_profile_job(
        workload_id,
        profile=BASELINE_ENERGY_PROFILE,
    )


def test_mutating_job_does_not_change_registry():

    workload_id = str(uuid4())

    original = jobs.build_profile_job(
        workload_id,
        profile=CPU1000_ENERGY_PROFILE,
    )

    modified = deepcopy(original)

    get_container(modified)["resources"]["limits"][
        "cpu"
    ] = "2000m"

    rebuilt = jobs.build_profile_job(
        workload_id,
        profile=CPU1000_ENERGY_PROFILE,
    )

    assert rebuilt == original
