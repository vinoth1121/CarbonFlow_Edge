from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from backend.app.control_centre_csp import (
    ControlCentreCSP,
    build_policy,
)

PATH = "/api/v1/research/control-centre"


def test_policy_restricts_script_execution():
    policy = build_policy()

    scripts = next(
        item for item in policy.split("; ")
        if item.startswith("script-src ")
    )

    assert "'unsafe-inline'" not in scripts
    assert "'unsafe-eval'" not in scripts
    assert scripts.count("'sha256-") >= 2
    assert "object-src 'none'" in policy
    assert "frame-ancestors 'none'" in policy


def test_dashboard_receives_csp():
    app = FastAPI()

    @app.get(PATH)
    def dashboard():
        return HTMLResponse("<html>Dashboard</html>")

    app.add_middleware(ControlCentreCSP)

    response = TestClient(app).get(PATH)

    assert response.status_code == 200
    assert response.headers["content-security-policy"]


def test_unrelated_routes_unchanged():
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "healthy"}

    app.add_middleware(ControlCentreCSP)

    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert "content-security-policy" not in response.headers


def test_unauthorized_response_unchanged():
    app = FastAPI()

    @app.get(PATH)
    def dashboard():
        return HTMLResponse("Unauthorized", status_code=401)

    app.add_middleware(ControlCentreCSP)

    response = TestClient(app).get(PATH)

    assert response.status_code == 401
