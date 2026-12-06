import json

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import local_auth as auth


PASSWORD = "test-only-strong-password"

HEADERS = {"Origin": auth.ORIGIN}


@pytest.fixture(scope="module")
def credentials():

    return auth.create_credentials(PASSWORD)


@pytest.fixture
def core():

    app = FastAPI()

    @app.get("/api/v1/example")
    def read():

        return {"available": True}

    @app.post("/api/v1/workloads")
    def mutate():

        return {"unexpected_mutation": True}

    @app.post(auth.DRAFT)
    def draft():

        return {"registered": False}

    return app


@pytest.fixture
def client(core, credentials):

    return TestClient(
        auth.create_gateway(core, credentials),
        base_url=auth.ORIGIN,
        follow_redirects=False,
    )


def login(client, password=PASSWORD):

    return client.post(
        "/auth/login",
        headers=HEADERS,
        data={
            "username": "admin",
            "password": password,
        },
    )


def test_anonymous_api_denied(client):

    assert client.get(
        "/api/v1/example"
    ).status_code == 401


def test_anonymous_browser_redirect(client):

    response = client.get(
        "/api/v1/example",
        headers={"Accept": "text/html"},
    )

    assert response.status_code == 303

    assert response.headers["location"] == "/auth/login"


def test_login_and_cookie(client):

    response = login(client)

    assert response.status_code == 303

    cookie = response.headers["set-cookie"].lower()

    assert "httponly" in cookie

    assert "samesite=strict" in cookie

    assert "max-age=1800" in cookie

    response = client.get("/api/v1/example")

    assert response.status_code == 200

    assert response.headers["cache-control"] == "no-store"


def test_wrong_password(client):

    assert login(
        client, "incorrect-password"
    ).status_code == 401

    assert client.get(
        "/api/v1/example"
    ).status_code == 401


def test_cross_origin_login(client):

    response = client.post(
        "/auth/login",
        headers={"Origin": "http://untrusted.example"},
        data={"username": "admin", "password": PASSWORD},
    )

    assert response.status_code == 403


def test_untrusted_host(client):

    response = client.get(
        "/auth/login",
        headers={"Host": "untrusted.example"},
    )

    assert response.status_code == 400


def test_logout_revokes_session(client):

    assert login(client).status_code == 303

    token = client.cookies.get(auth.COOKIE)

    assert client.post(
        "/auth/logout",
        headers=HEADERS,
    ).status_code == 303

    response = client.get(
        "/api/v1/example",
        headers={"Cookie": f"{auth.COOKIE}={token}"},
    )

    assert response.status_code == 401


def test_session_expiration(core, credentials):

    clock = [100.0]

    gateway = auth.create_gateway(
        core,
        credentials,
        clock=lambda: clock[0],
    )

    client = TestClient(
        gateway,
        base_url=auth.ORIGIN,
        follow_redirects=False,
    )

    assert login(client).status_code == 303

    assert client.get(
        "/api/v1/example"
    ).status_code == 200

    clock[0] += auth.SESSION_SECONDS

    assert client.get(
        "/api/v1/example"
    ).status_code == 401


def test_authenticated_mutation_blocked(client):

    assert login(client).status_code == 303

    assert client.post(
        "/api/v1/workloads",
        headers=HEADERS,
    ).status_code == 403


def test_draft_validation_origin_required(client):

    assert login(client).status_code == 303

    assert client.post(
        auth.DRAFT
    ).status_code == 403

    assert client.post(
        auth.DRAFT,
        headers={
            "Origin": "http://untrusted.example"
        },
    ).status_code == 403

    assert client.post(
        auth.DRAFT,
        headers=HEADERS,
    ).status_code == 200


def test_login_rate_limit(client, monkeypatch):

    monkeypatch.setattr(
        auth,
        "verify_password",
        lambda *args: False,
    )

    for _ in range(auth.MAX_LOGIN_ATTEMPTS):

        assert login(client).status_code == 401

    assert login(client).status_code == 429


def test_credential_file_roundtrip(
    tmp_path, credentials
):

    tmp_path.chmod(0o700)

    path = tmp_path / "admin.json"

    path.write_text(json.dumps(credentials))

    path.chmod(0o600)

    loaded = auth.load_credentials(path)

    assert loaded == credentials

    assert PASSWORD not in path.read_text()

    assert auth.verify_password(
        loaded, "admin", PASSWORD
    )


def test_insecure_credential_permissions(
    tmp_path, credentials
):

    tmp_path.chmod(0o700)

    path = tmp_path / "admin.json"

    path.write_text(json.dumps(credentials))

    path.chmod(0o644)

    with pytest.raises(ValueError):

        auth.load_credentials(path)
