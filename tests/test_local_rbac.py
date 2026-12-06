"""Authentication and authorization regression tests."""

import os

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import local_auth as auth
from backend.app import local_rbac as rbac


ADMIN_NAME = "custom-admin"

ADMIN_PIN = "4826"

OPERATOR_PASSWORD = "operator-test-only-password"

VIEWER_PASSWORD = "viewer-test-only-password"

ORIGIN = {"Origin": auth.ORIGIN}


@pytest.fixture(scope="module")
def credentials():

    admin = auth.create_credentials(ADMIN_PIN)

    admin["username"] = ADMIN_NAME

    operator = rbac.create_secondary_credentials(
        "operator-test",
        OPERATOR_PASSWORD,
    )

    viewer = rbac.create_secondary_credentials(
        "viewer-test",
        VIEWER_PASSWORD,
    )

    return admin, operator, viewer


@pytest.fixture
def setup(tmp_path, credentials):

    tmp_path.chmod(0o700)

    path = tmp_path / "users.json"

    core = FastAPI()

    @core.get(auth.DASHBOARD)
    def dashboard():

        return {"available": True}

    @core.post(auth.DRAFT)
    def draft():

        return {"registered": False}

    @core.post("/api/v1/workloads")
    def forbidden_mutation():

        raise AssertionError(
            "Mutation reached the core application"
        )

    @core.get("/unexpected-route")
    def unexpected():

        raise AssertionError(
            "Unlisted route reached the application"
        )

    clock = [100.0]

    gateway = rbac.create_gateway(
        core,
        credentials[0],
        path,
        clock=lambda: clock[0],
    )

    gateway.registry.add(
        "operator", credentials[1]
    )

    gateway.registry.add(
        "viewer", credentials[2]
    )

    def client():

        return TestClient(
            gateway,
            base_url=auth.ORIGIN,
            follow_redirects=False,
        )

    return gateway, client, clock, path


def login(client, username, password):

    return client.post(
        "/auth/login",
        headers=ORIGIN,
        data={
            "username": username,
            "password": password,
        },
    )


def admin_login(client):

    assert login(
        client,
        ADMIN_NAME,
        ADMIN_PIN,
    ).status_code == 303


def test_anonymous_denied(setup):

    _, client, _, _ = setup

    assert client().get(
        auth.DASHBOARD
    ).status_code == 401


def test_preserved_custom_admin_pin(setup):

    _, client, _, _ = setup

    session = client()

    admin_login(session)

    data = session.get("/auth/me").json()

    assert data["username"] == ADMIN_NAME
    assert data["role"] == "administrator"


@pytest.mark.parametrize(
    "username,password,role,draft_status",
    [
        (
            ADMIN_NAME,
            ADMIN_PIN,
            "administrator",
            200,
        ),
        (
            "operator-test",
            OPERATOR_PASSWORD,
            "operator",
            200,
        ),
        (
            "viewer-test",
            VIEWER_PASSWORD,
            "viewer",
            403,
        ),
    ],
)
def test_role_permissions(
    setup,
    username,
    password,
    role,
    draft_status,
):

    _, client, _, _ = setup

    session = client()

    assert login(
        session, username, password
    ).status_code == 303

    assert session.get(
        "/auth/me"
    ).json()["role"] == role

    assert session.get(
        auth.DASHBOARD
    ).status_code == 200

    assert session.post(
        auth.DRAFT,
        headers=ORIGIN,
        json={},
    ).status_code == draft_status

    assert session.post(
        "/api/v1/workloads",
        headers=ORIGIN,
        json={},
    ).status_code == 403


def test_admin_creates_account(setup):

    gateway, client, _, path = setup

    session = client()

    admin_login(session)

    response = session.post(
        "/auth/users/create",
        headers=ORIGIN,
        data={
            "username": "new-viewer",
            "role": "viewer",
            "password": "new-viewer-test-password",
            "confirmation": "new-viewer-test-password",
        },
    )

    assert response.status_code == 303

    assert gateway.registry.find(
        "new-viewer"
    )["role"] == "viewer"

    assert "new-viewer-test-password" not in path.read_text()

    assert os.stat(path).st_mode & 0o077 == 0

    other = client()

    assert login(
        other,
        "new-viewer",
        "new-viewer-test-password",
    ).status_code == 303


def test_removal_revokes_active_sessions(setup):

    _, client, _, _ = setup

    admin = client()
    viewer = client()

    admin_login(admin)

    assert login(
        viewer,
        "viewer-test",
        VIEWER_PASSWORD,
    ).status_code == 303

    assert viewer.get(
        auth.DASHBOARD
    ).status_code == 200

    response = admin.post(
        "/auth/users/delete",
        headers=ORIGIN,
        data={
            "username": "viewer-test",
            "confirm": "yes",
        },
    )

    assert response.status_code == 303

    assert viewer.get(
        auth.DASHBOARD
    ).status_code == 401


def test_viewer_cannot_manage_users(setup):

    _, client, _, _ = setup

    viewer = client()

    assert login(
        viewer,
        "viewer-test",
        VIEWER_PASSWORD,
    ).status_code == 303

    assert viewer.get(
        "/auth/users"
    ).status_code == 403

    assert viewer.post(
        "/auth/users/create",
        headers=ORIGIN,
        data={},
    ).status_code == 403

    assert viewer.post(
        "/auth/users/delete",
        headers=ORIGIN,
        data={},
    ).status_code == 403


def test_operator_cannot_manage_users(setup):

    _, client, _, _ = setup

    operator = client()

    assert login(
        operator,
        "operator-test",
        OPERATOR_PASSWORD,
    ).status_code == 303

    assert operator.get(
        "/auth/users"
    ).status_code == 403

    assert operator.post(
        "/auth/users/create",
        headers=ORIGIN,
        data={},
    ).status_code == 403


def test_cross_origin_denied(setup):

    _, client, _, _ = setup

    session = client()

    admin_login(session)

    assert session.post(
        auth.DRAFT,
        headers={"Origin": "null"},
        json={},
    ).status_code == 403

    assert session.post(
        auth.DRAFT,
        headers={"Origin": "http://untrusted.example"},
        json={},
    ).status_code == 403

    assert session.post(
        auth.DRAFT,
        json={},
    ).status_code == 403


def test_rate_limiting(setup, monkeypatch):

    _, client, _, _ = setup

    session = client()

    monkeypatch.setattr(
        auth,
        "verify_password",
        lambda *args: False,
    )

    for _ in range(auth.MAX_LOGIN_ATTEMPTS):

        assert login(
            session,
            ADMIN_NAME,
            "wrong",
        ).status_code == 401

    assert login(
        session,
        ADMIN_NAME,
        "wrong",
    ).status_code == 429


def test_session_expiration(setup):

    _, client, clock, _ = setup

    session = client()

    admin_login(session)

    clock[0] += auth.SESSION_SECONDS

    assert session.get(
        auth.DASHBOARD
    ).status_code == 401


def test_unlisted_route_blocked(setup):

    _, client, _, _ = setup

    session = client()

    admin_login(session)

    assert session.get(
        "/unexpected-route"
    ).status_code == 403


def test_cannot_remove_administrator(setup):

    gateway, client, _, _ = setup

    session = client()

    admin_login(session)

    assert session.post(
        "/auth/users/delete",
        headers=ORIGIN,
        data={
            "username": ADMIN_NAME,
            "confirm": "yes",
        },
    ).status_code == 400

    assert gateway.registry.find(ADMIN_NAME) is not None


def test_registry_persistence(setup, credentials):

    _, _, _, path = setup

    restored = rbac.UserRegistry(
        credentials[0],
        path,
    )

    assert restored.find(
        "operator-test"
    )["role"] == "operator"

    assert restored.find(
        "viewer-test"
    )["role"] == "viewer"

    assert restored.admin_credentials == credentials[0]


def test_new_users_require_stronger_password():

    with pytest.raises(ValueError):

        rbac.create_secondary_credentials(
            "short-password",
            "1234",
        )


def test_no_role_escalation(setup):

    _, client, _, _ = setup

    session = client()

    admin_login(session)

    assert session.post(
        "/auth/users/create",
        headers=ORIGIN,
        data={
            "username": "second-admin",
            "role": "administrator",
            "password": "test-only-password-123",
            "confirmation": "test-only-password-123",
        },
    ).status_code == 400


def test_logout(setup):

    _, client, _, _ = setup

    session = client()

    admin_login(session)

    token = session.cookies.get(auth.COOKIE)

    assert session.post(
        "/auth/logout",
        headers=ORIGIN,
    ).status_code == 303

    assert session.get(
        auth.DASHBOARD,
        headers={
            "Cookie": f"{auth.COOKIE}={token}",
        },
    ).status_code == 401
