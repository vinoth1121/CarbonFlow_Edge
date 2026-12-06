from fastapi.testclient import TestClient

from backend.app.main import app


PAGE = "/api/v1/research/workload-centre"

DRAFT = "/api/v1/research/workload-draft/validate"

CLIENT = TestClient(app)


def test_workload_page():

    response = CLIENT.get(PAGE)

    assert response.status_code == 200
    assert "Workload Command Centre" in response.text
    assert response.headers["cache-control"] == "no-store"


def test_existing_workload_api_binding():

    response = CLIENT.get(PAGE)

    assert "/api/v1/workloads?" in response.text
    assert "/runs?limit=100" in response.text


def test_control_centre_integration():

    response = CLIENT.get(
        "/api/v1/research/control-centre"
    )

    assert response.status_code == 200
    assert PAGE in response.text
    assert 'data-page="workloads"' in response.text


def test_valid_draft():

    response = CLIENT.post(
        DRAFT,
        json={
            "name": "schema-validation-only",
            "criticality": "standard",
            "cpu_millicores": 250,
            "memory_mib": 256,
            "allow_delay": False,
        },
    )

    assert response.status_code == 200

    result = response.json()

    assert result["status"] == "draft_validated"

    for field in (
        "registered",
        "execution_authorized",
        "workload_submitted",
        "database_modified",
        "cluster_feasibility_verified",
    ):
        assert result[field] is False


def test_invalid_cpu_request():

    response = CLIENT.post(
        DRAFT,
        json={
            "name": "invalid-cpu",
            "cpu_millicores": -1,
        },
    )

    assert response.status_code == 422


def test_delayed_critical_workload():

    response = CLIENT.post(
        DRAFT,
        json={
            "name": "invalid-critical",
            "criticality": "critical",
            "allow_delay": True,
            "deadline_at": "2099-01-01T00:00:00Z",
        },
    )

    assert response.status_code == 422


def test_delay_requires_deadline():

    response = CLIENT.post(
        DRAFT,
        json={
            "name": "invalid-delay",
            "allow_delay": True,
        },
    )

    assert response.status_code == 422


def test_workload_page_cannot_mutate():

    assert CLIENT.post(PAGE).status_code == 405
