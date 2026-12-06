import pytest

from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.api.routes import research_decision as rd


@pytest.fixture
def records():

    result = []

    for cpu, energy, runtime in (
        (500, 85, 230),
        (1000, 100, 85),
    ):

        for index in range(3):

            result.append({
                "experiment_id": f"{cpu}-{index}",
                "cpu_limit_millicores": cpu,
                "iterations": 200_000_000,
                "checksum": 16315,
                "energy_scope": "attributed_cpu_package",
                "observed_energy_joules": energy,
                "elapsed_seconds": runtime,
                "accepted": True,
                "extrapolated": False,
            })

    return result


def test_urgent_workload(records):

    result = rd.recommend(
        records, 100, 675, 350, 60, True
    )

    assert result["carbon_aware"][
        "cpu_limit_millicores"
    ] == 1000

    assert result["carbon_aware"]["timing"] == "immediate"


def test_flexible_workload(records):

    result = rd.recommend(
        records, 300, 675, 350, 60, True
    )

    assert result["carbon_aware"][
        "cpu_limit_millicores"
    ] == 500

    assert result["carbon_aware"]["timing"] == "delayed"


def test_no_delay(records):

    result = rd.recommend(
        records, 300, 675, 350, 60, False
    )

    assert len(result["candidates"]) == 2

    assert result["carbon_aware"]["timing"] == "immediate"


def test_impossible_deadline(records):

    result = rd.recommend(
        records, 30, 675, 350, 60, True
    )

    assert result["carbon_aware"] is None

    assert result["status"] == "no_feasible_candidate"


def test_zero_intensity(records):

    result = rd.recommend(
        records, 300, 0, 0, 60, True
    )

    assert result[
        "estimated_carbon_reduction_percent"
    ] is None


def test_invalid_evidence(records):

    records[0]["iterations"] = 1

    with pytest.raises(ValueError):

        rd.recommend(
            records, 300, 675, 350, 60, True
        )


def test_duplicate_records(records):

    records[1]["experiment_id"] = records[0]["experiment_id"]

    with pytest.raises(ValueError):

        rd.recommend(
            records, 300, 675, 350, 60, True
        )


def test_invalid_intensity(records):

    with pytest.raises(ValueError):

        rd.recommend(
            records, 300, -1, 350, 60, True
        )


def test_advisory_protection(records):

    result = rd.recommend(
        records, 300, 675, 350, 60, True
    )

    assert result["execution_authorized"] is False
    assert result["production_qualified"] is False
    assert result["deadline_guaranteed"] is False
    assert result["live_carbon_data"] is False


def test_dashboard():

    response = TestClient(app).get(
        "/api/v1/research/scheduler"
    )

    assert response.status_code == 200

    assert "Scheduling Command Centre" in response.text


def test_read_only():

    response = TestClient(app).post(
        "/api/v1/research/decision"
    )

    assert response.status_code == 405


def test_invalid_query():

    response = TestClient(app).get(
        "/api/v1/research/decision",
        params={"deadline_seconds": -1},
    )

    assert response.status_code == 422
