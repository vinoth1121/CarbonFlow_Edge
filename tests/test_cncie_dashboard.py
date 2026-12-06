from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.cncie_research_api import router


def test_dashboard_renders():
    app = FastAPI()
    app.include_router(router)

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/research/cncie/dashboard"
        )

        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert "738.20" in response.text
        assert "34.78%" in response.text
        assert "Ridge" in response.text
        assert "131" in response.text


def test_dashboard_read_only():
    app = FastAPI()
    app.include_router(router)

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/research/cncie/dashboard"
        )

        assert "Scheduler eligibility: DISABLED" in response.text
        assert "Execution authorization: DISABLED" in response.text
        assert "<script" not in response.text.lower()
        assert response.headers["cache-control"] == "no-store"

        response = client.post(
            "/api/v1/research/cncie/dashboard"
        )

        assert response.status_code == 405
