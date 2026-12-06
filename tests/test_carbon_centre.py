from fastapi.testclient import TestClient

from backend.app.main import app


CLIENT = TestClient(app)

PATH = "/api/v1/research/carbon-centre"


def test_carbon_dashboard():

    response = CLIENT.get(PATH)

    assert response.status_code == 200
    assert "Carbon Intelligence Command Centre" in response.text


def test_dashboard_no_cache():

    assert CLIENT.get(PATH).headers[
        "cache-control"
    ] == "no-store"


def test_dashboard_read_only():

    assert CLIENT.post(PATH).status_code == 405


def test_existing_carbon_api_binding():

    response = CLIENT.get(PATH)

    assert "/api/v1/carbon/intensity/" in response.text

    assert "allow_national_proxy" in response.text


def test_carbon_control_centre_integration():

    response = CLIENT.get(
        "/api/v1/research/control-centre"
    )

    assert response.status_code == 200
    assert PATH in response.text
    assert 'data-page="carbon"' in response.text


def test_scientific_protection_disclosures():

    response = CLIENT.get(PATH)

    assert "CO₂ and lifecycle CO₂e" in response.text

    assert "does not authorize workload execution" in response.text

    assert "never as zero emissions" in response.text
