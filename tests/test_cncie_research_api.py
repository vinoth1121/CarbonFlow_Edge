import json

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import cncie_research_api
from backend.app.services.cncie_research import (
    research_status,
)


def test_cncie_research_status():

    result = research_status(
        cncie_research_api.REPORT
    )

    assert result["engine"] == "CNCIE"
    assert result["region"] == "IN-TN"
    assert result["selected_model"] == "ridge"
    assert result["held_out_samples"] == 131


def test_forecast_improvement():

    result = research_status(
        cncie_research_api.REPORT
    )

    assert result[
        "mae_improvement_percent"
    ] == pytest.approx(34.77984276763861)


def test_execution_remains_disabled():

    result = research_status(
        cncie_research_api.REPORT
    )

    assert result["research_only"] is True
    assert result["scheduler_eligible"] is False
    assert result["execution_authorized"] is False
    assert result["live_forecast_qualified"] is False


def test_api_response():

    app = FastAPI()
    app.include_router(cncie_research_api.router)

    with TestClient(app) as client:

        response = client.get(
            "/api/v1/research/cncie/status"
        )

        assert response.status_code == 200

        data = response.json()

        assert data["engine"] == "CNCIE"
        assert data["execution_authorized"] is False


def test_missing_report(monkeypatch, tmp_path):

    monkeypatch.setattr(
        cncie_research_api,
        "REPORT",
        tmp_path / "missing.json",
    )

    app = FastAPI()
    app.include_router(cncie_research_api.router)

    with TestClient(app) as client:

        response = client.get(
            "/api/v1/research/cncie/status"
        )

        assert response.status_code == 503


@pytest.mark.parametrize(
    "field,value",
    [
        ("region", "UNKNOWN"),
        ("unit", "invalid"),
    ],
)
def test_invalid_metadata(tmp_path, field, value):

    data = json.loads(
        cncie_research_api.REPORT.read_text()
    )

    data[field] = value

    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))

    with pytest.raises(ValueError):
        research_status(path)


def test_invalid_forecast_value(tmp_path):

    data = json.loads(
        cncie_research_api.REPORT.read_text()
    )

    data["experimental_forecast"][
        "estimated_intensity_gco2_kwh"
    ] = -100

    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))

    with pytest.raises(ValueError):
        research_status(path)
