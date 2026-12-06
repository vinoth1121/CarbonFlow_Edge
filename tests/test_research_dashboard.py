"""Research dashboard route and integration contract."""

from fastapi.testclient import TestClient

from backend.app.main import app


PATH = "/api/v1/research/dashboard"


def test_dashboard_available():

    response = TestClient(app).get(PATH)

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "CarbonFlow-Edge" in response.text


def test_live_api_binding():

    response = TestClient(app).get(PATH)

    assert "./fixed-work-results?" in response.text
    assert "evidence_verified" in response.text
    assert "fetch(" in response.text


def test_research_scope_disclosure():

    response = TestClient(app).get(PATH)

    assert "Not a live forecast" in response.text
    assert "execution remain disabled" in response.text


def test_dashboard_read_only():

    response = TestClient(app).post(PATH)

    assert response.status_code == 405


def test_dashboard_no_cache():

    response = TestClient(app).get(PATH)

    assert response.headers["cache-control"] == "no-store"
