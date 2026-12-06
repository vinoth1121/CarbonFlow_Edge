"""Historical decision explorer integration tests."""

from fastapi.testclient import TestClient

from backend.app.main import app


CLIENT = TestClient(app)

PATH = "/api/v1/research/decision-history"


def test_audit_dashboard():

    response = CLIENT.get(PATH)

    assert response.status_code == 200
    assert "Decision Audit Explorer" in response.text


def test_dashboard_no_cache():

    assert CLIENT.get(PATH).headers[
        "cache-control"
    ] == "no-store"


def test_dashboard_read_only():

    assert CLIENT.post(PATH).status_code == 405


def test_existing_decision_api_binding():

    response = CLIENT.get(PATH)

    assert "/api/v1/decisions" in response.text
    assert "evaluation_snapshot" in response.text


def test_control_centre_integration():

    response = CLIENT.get(
        "/api/v1/research/control-centre"
    )

    assert response.status_code == 200
    assert PATH in response.text
    assert 'data-page="audit"' in response.text


def test_scientific_disclosures():

    response = CLIENT.get(PATH)

    assert "not actual" in response.text
    assert "Caller-supplied" in response.text


def test_audit_export_available():

    response = CLIENT.get(PATH)

    assert "Export selected JSON" in response.text
    assert "createObjectURL" in response.text
