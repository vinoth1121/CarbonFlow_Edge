"""Research scheduling constraints and safety tests."""

import pytest

from fastapi.testclient import TestClient

from backend.app.services.research_scheduler import (
    evaluate_scenario,
)

from backend.app.api.routes import research_schedule

from backend.app.main import app


ADVICE = {
    "research_evaluation_verified": True,
    "energy_scope": "attributed_cpu_package",
    "cpu_limit_millicores": 500,
    "duration_seconds": 120,
    "execution_authorized": False,
    "predicted_energy_joules": 45.309821,
    "model_provenance": {"test": "synthetic"},
}


def scenario(**changes):

    inputs = {
        "advice": ADVICE,
        "cpu_limit": 500,
        "current_intensity": 675,
        "future_intensity": 350,
        "delay_seconds": 3600,
        "deadline_seconds": 7200,
    }

    inputs.update(changes)

    return evaluate_scenario(**inputs)


def test_lower_carbon_scenario():

    result = scenario()

    assert result["when"][
        "hypothetical_preference"
    ] == "delayed"

    assert result["when"][
        "hypothetical_reduction_percent"
    ] == pytest.approx(
        100 * (675 - 350) / 675
    )


def test_whole_device_guard_preserved():

    result = scenario()

    unified = result["unified_scheduler"]

    assert unified["carbon_optimized"] is False

    assert unified[
        "carbon_comparison_available"
    ] is False

    assert unified["recommendation"] == "immediate"

    assert all(
        item["unified_score_status"]
        == "whole_device_energy_required"
        for item in result["candidates"]
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"criticality": "critical"},
        {"allow_delay": False},
        {"deadline_seconds": 600},
        {"future_intensity": 800},
        {"future_intensity": 675},
        {"future_intensity": 660},
        {"current_intensity": 0},
    ],
)
def test_delay_restrictions(changes):

    result = scenario(**changes)

    assert result["when"][
        "hypothetical_preference"
    ] == "immediate"

    assert result["when"][
        "hypothetical_reduction_percent"
    ] is None


@pytest.mark.parametrize(
    "changes",
    [
        {"node_ready": False},
        {"available_cpu_millicores": 100},
        {"available_memory_mib": 64},
        {"deadline_seconds": 60},
    ],
)
def test_no_feasible_candidate(changes):

    result = scenario(**changes)

    assert result["when"][
        "hypothetical_preference"
    ] is None

    assert result["unified_scheduler"][
        "recommendation"
    ] is None


def test_no_execution_authorization():

    result = scenario()

    assert result["execution_authorized"] is False
    assert result["production_qualified"] is False
    assert result["database_modified"] is False
    assert result["workload_submitted"] is False

    assert result["where"][
        "live_node_verified"
    ] is False

    assert result["which"][
        "cross_profile_optimization"
    ] is False


def test_api_integration(monkeypatch):

    monkeypatch.setattr(
        research_schedule,
        "verified_advice",
        lambda cpu, intensity: ADVICE,
    )

    client = TestClient(app)

    response = client.get(
        "/api/v1/research/scheduling-scenario",
        params={
            "cpu_limit_millicores": 500,
            "current_intensity": 675,
            "future_intensity": 350,
        },
    )

    assert response.status_code == 200

    assert response.json()[
        "execution_authorized"
    ] is False


def test_unsupported_cpu_api():

    client = TestClient(app)

    response = client.get(
        "/api/v1/research/scheduling-scenario",
        params={
            "cpu_limit_millicores": 750,
            "current_intensity": 675,
            "future_intensity": 350,
        },
    )

    assert response.status_code == 422
