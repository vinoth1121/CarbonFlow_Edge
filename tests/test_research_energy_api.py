"""Read-only energy advisory API tests."""

from unittest.mock import Mock

import pytest

from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.api.routes import research_energy
from tools import campaign_advisory


URL = "/api/v1/research/energy-advisory"

ENERGIES = {
    "250": 16.530732,
    "500": 45.309821,
    "1000": 139.149480,
}


@pytest.fixture
def environment(monkeypatch):

    artifact = {
        "selected_model": "profile_median",
        "model": {
            "type": "profile_median",
            "median_energy_joules": ENERGIES,
        },
    }

    evaluation = {
        "overall_metrics": {
            "mae_joules": 2.863505,
            "rmse_joules": 3.642174,
            "mape_percent": 5.34374,
        },
        "profile_metrics": {
            cpu: {
                "mae_joules": 1.0,
                "mape_percent": 5.0,
                "observations": 2,
            }
            for cpu in ENERGIES
        },
    }

    provenance = {
        "model_manifest_sha256": "a" * 64,
        "evaluation_manifest_sha256": "b" * 64,
        "dataset_manifest_sha256": "c" * 64,
    }

    loader = Mock(
        return_value=(
            artifact,
            evaluation,
            provenance,
        )
    )

    monkeypatch.setattr(
        campaign_advisory,
        "load_verified_model",
        loader,
    )

    return TestClient(app), loader


@pytest.mark.parametrize(
    "cpu",
    [250, 500, 1000],
)
def test_supported_profiles(environment, cpu):

    client, loader = environment

    response = client.get(
        URL,
        params={
            "cpu_limit_millicores": cpu,
            "carbon_intensity_gco2_per_kwh": 675,
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["predicted_energy_joules"] == (
        ENERGIES[str(cpu)]
    )

    assert data["estimated_carbon_grams"] == (
        pytest.approx(
            ENERGIES[str(cpu)] * 675 / 3_600_000
        )
    )

    assert data["execution_profile"] == (
        research_energy.PROFILES[cpu]
    )

    assert data["research_evaluation_verified"] is True

    assert data["production_qualified"] is False
    assert data["execution_authorized"] is False
    assert data["database_modified"] is False
    assert data["workload_submitted"] is False

    assert data["carbon_is_live_measurement"] is False
    assert data["runtime_environment_verified"] is False

    loader.assert_called_once()


@pytest.mark.parametrize(
    "params",
    [
        {"cpu_limit_millicores": 750},
        {"cpu_limit_millicores": -250},
        {"cpu_limit_millicores": "invalid"},
        {"cpu_request_millicores": 500},
        {"memory_limit_mib": 256},
        {"duration_seconds": 240},
        {"carbon_intensity_gco2_per_kwh": -1},
        {"carbon_intensity_gco2_per_kwh": "nan"},
        {"carbon_intensity_gco2_per_kwh": "inf"},
        {"carbon_intensity_gco2_per_kwh": 5001},
    ],
)
def test_invalid_configuration(environment, params):

    client, loader = environment

    response = client.get(
        URL,
        params={
            "cpu_limit_millicores": 250,
            **params,
        },
    )

    assert response.status_code == 422

    loader.assert_not_called()


def test_carbon_is_optional(environment):

    client, _ = environment

    response = client.get(
        URL,
        params={"cpu_limit_millicores": 500},
    )

    assert response.status_code == 200

    assert "estimated_carbon_grams" not in (
        response.json()
    )


def test_zero_carbon_intensity(environment):

    client, _ = environment

    response = client.get(
        URL,
        params={
            "cpu_limit_millicores": 500,
            "carbon_intensity_gco2_per_kwh": 0,
        },
    )

    assert response.status_code == 200

    assert response.json()["estimated_carbon_grams"] == 0


def test_corrupted_evidence_fails_closed(environment):

    client, loader = environment

    loader.side_effect = ValueError(
        "Private evidence checksum mismatch"
    )

    response = client.get(
        URL,
        params={"cpu_limit_millicores": 250},
    )

    assert response.status_code == 503

    assert "Private evidence" not in response.text


def test_post_is_not_supported(environment):

    client, loader = environment

    response = client.post(
        URL,
        json={"cpu_limit_millicores": 250},
    )

    assert response.status_code == 405

    loader.assert_not_called()


def test_openapi_registration(environment):

    client, _ = environment

    schema = client.get("/openapi.json").json()

    assert "get" in schema["paths"][URL]
    assert "post" not in schema["paths"][URL]
