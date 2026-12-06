"""Tests for read-only fixed-work results."""

import pytest

from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.api.routes import research_results as rr


EXAMPLE = {
    "cpu500_mean_observed_energy_joules": 80,
    "cpu1000_mean_observed_energy_joules": 100,
    "actual_carbon_savings_measured": False,
    "execution_authorized": False,
}


def test_equal_intensity():

    result = rr.carbon_scenario(EXAMPLE, 675, 675)

    assert result[
        "estimated_carbon_reduction_percent"
    ] == pytest.approx(20)


def test_lower_future_intensity():

    result = rr.carbon_scenario(EXAMPLE, 675, 350)

    assert result[
        "estimated_carbon_reduction_percent"
    ] == pytest.approx(
        100 * (1 - (80 * 350) / (100 * 675))
    )


def test_zero_intensity():

    result = rr.carbon_scenario(EXAMPLE, 0, 0)

    assert result[
        "estimated_carbon_reduction_percent"
    ] is None


@pytest.mark.parametrize(
    "intensity",
    [-1, 5001, float("nan"), float("inf")],
)
def test_invalid_intensity(intensity):

    with pytest.raises(ValueError):

        rr.carbon_scenario(EXAMPLE, intensity, 350)


def test_read_only_api(monkeypatch):

    monkeypatch.setattr(
        rr,
        "load_verified_results",
        lambda: dict(EXAMPLE),
    )

    client = TestClient(app)

    response = client.get(
        "/api/v1/research/fixed-work-results"
    )

    assert response.status_code == 200
    assert response.json()["execution_authorized"] is False


def test_scenario_api(monkeypatch):

    monkeypatch.setattr(
        rr,
        "load_verified_results",
        lambda: dict(EXAMPLE),
    )

    client = TestClient(app)

    response = client.get(
        "/api/v1/research/fixed-work-results",
        params={
            "current_intensity": 675,
            "future_intensity": 350,
        },
    )

    assert response.status_code == 200

    assert response.json()["carbon_scenario"][
        "actual_carbon_savings_measured"
    ] is False


def test_incomplete_scenario():

    response = TestClient(app).get(
        "/api/v1/research/fixed-work-results",
        params={"current_intensity": 675},
    )

    assert response.status_code == 422


def test_unverified_evidence(monkeypatch):

    def fail():
        raise ValueError("Invalid evidence")

    monkeypatch.setattr(
        rr, "load_verified_results", fail
    )

    response = TestClient(app).get(
        "/api/v1/research/fixed-work-results"
    )

    assert response.status_code == 503


def test_post_disabled():

    response = TestClient(app).post(
        "/api/v1/research/fixed-work-results"
    )

    assert response.status_code == 405
