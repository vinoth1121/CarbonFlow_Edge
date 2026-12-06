"""Unified application integration tests."""

from fastapi.testclient import TestClient

from backend.app.main import app


PATH = "/api/v1/research/control-centre"


def test_control_centre_available():

    response = TestClient(app).get(PATH)

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "CARBONFLOW" in response.text


def test_research_module():

    response = TestClient(app).get(PATH)

    assert "/api/v1/research/dashboard" in response.text


def test_operations_module():

    response = TestClient(app).get(PATH)

    assert "/api/v1/research/operations" in response.text


def test_scheduler_module():

    response = TestClient(app).get(PATH)

    assert "/api/v1/research/scheduler" in response.text


def test_read_only():

    response = TestClient(app).post(PATH)

    assert response.status_code == 405


def test_no_cache():

    response = TestClient(app).get(PATH)

    assert response.headers["cache-control"] == "no-store"


def test_all_modules_available():

    client = TestClient(app)

    for route in (
        "/api/v1/research/dashboard",
        "/api/v1/research/operations",
        "/api/v1/research/scheduler",
    ):

        assert client.get(route).status_code == 200
