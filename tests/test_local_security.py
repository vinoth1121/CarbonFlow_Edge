"""Local hardening regression tests."""

import json

from pathlib import Path

import pytest

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.app import local_auth as auth
from backend.app import local_rbac as rbac
from backend.app import local_security as security


PASSWORD = "security-test-only-password"

VIEWER_PASSWORD = "viewer-test-only-password"

ORIGIN = {"Origin": auth.ORIGIN}


@pytest.fixture(scope="module")
def credentials():

    return (
        auth.create_credentials(PASSWORD),
        rbac.create_secondary_credentials(
            "security-viewer",
            VIEWER_PASSWORD,
        ),
    )


@pytest.fixture
def setup(tmp_path, credentials):

    tmp_path.chmod(0o700)

    core = FastAPI()

    @core.get(auth.DASHBOARD)
    def dashboard():

        return {"available": True}

    @core.post(auth.DRAFT)
    async def draft(request: Request):

        return {
            "registered": False,
            "draft": await request.json(),
        }

    @core.post("/api/v1/workloads")
    def mutation():

        raise AssertionError(
            "Forbidden mutation reached the core"
        )

    gateway = rbac.create_gateway(
        core,
        credentials[0],
        tmp_path / "users.json",
    )

    gateway.registry.add(
        "viewer", credentials[1]
    )

    hardened = security.create_gateway(
        gateway,
        tmp_path / "security-audit.jsonl",
    )

    client = TestClient(
        hardened,
        base_url=auth.ORIGIN,
        follow_redirects=False,
    )

    return hardened, client, credentials[0]["username"]


def login(setup, viewer=False):

    _, client, username = setup

    return client.post(
        "/auth/login",
        headers=ORIGIN,
        data={
            "username": (
                "security-viewer" if viewer else username
            ),
            "password": (
                VIEWER_PASSWORD if viewer else PASSWORD
            ),
        },
    )


def test_security_headers(setup):

    _, client, _ = setup

    response = client.get("/auth/login")

    assert response.status_code == 200

    for name, value in security.SECURITY_HEADERS.items():

        assert response.headers[name] == value

    assert len(response.headers["X-Request-ID"]) == 32

    assert "content-security-policy" in response.headers


def test_anonymous_access_denied(setup):

    _, client, _ = setup

    assert client.get(
        auth.DASHBOARD
    ).status_code == 401


def test_admin_and_draft_body_preserved(setup):

    _, client, _ = setup

    assert login(setup).status_code == 303

    response = client.post(
        auth.DRAFT,
        headers=ORIGIN,
        json={"test": "draft"},
    )

    assert response.status_code == 200

    assert response.json() == {
        "registered": False,
        "draft": {"test": "draft"},
    }

    assert client.post(
        "/api/v1/workloads",
        headers=ORIGIN,
        json={},
    ).status_code == 403


def test_viewer_mutation_denied(setup):

    _, client, _ = setup

    assert login(setup, viewer=True).status_code == 303

    assert client.get(
        auth.DASHBOARD
    ).status_code == 200

    assert client.post(
        auth.DRAFT,
        headers=ORIGIN,
        json={},
    ).status_code == 403


def test_cross_origin_denied(setup):

    _, client, _ = setup

    assert login(setup).status_code == 303

    assert client.post(
        auth.DRAFT,
        headers={"Origin": "null"},
        json={},
    ).status_code == 403


def test_oversized_request_denied(setup):

    _, client, _ = setup

    assert client.post(
        "/auth/login",
        headers=ORIGIN,
        content=b"x" * (
            security.MAX_BODY_BYTES + 1
        ),
    ).status_code == 413


def test_streamed_request_limit(setup):

    _, client, _ = setup

    assert client.post(
        "/auth/login",
        headers=ORIGIN,
        content=iter([
            b"x" * 40000,
            b"y" * 40000,
        ]),
    ).status_code == 413


def test_unsupported_method(setup):

    _, client, _ = setup

    assert client.delete(
        "/auth/users",
        headers=ORIGIN,
    ).status_code == 405


def test_encoded_path_denied(setup):

    _, client, _ = setup

    assert client.get(
        "/auth%2Flogin"
    ).status_code == 400


def test_audit_contains_no_credentials(setup):

    hardened, client, _ = setup

    response = login(setup)

    assert response.status_code == 303

    token = client.cookies.get(auth.COOKIE)

    content = hardened.journal.path.read_text()

    assert PASSWORD not in content
    assert token not in content

    events = [
        json.loads(line)
        for line in content.splitlines()
    ]

    identifier = response.headers["X-Request-ID"]

    assert any(
        event["request_id"] == identifier
        and event["status"] == 303
        for event in events
    )


def test_audit_failure_blocks_post(setup, monkeypatch):

    hardened, client, _ = setup

    def unavailable(event):

        raise OSError("Test journal failure")

    monkeypatch.setattr(
        hardened.journal,
        "append",
        unavailable,
    )

    assert client.post(
        "/auth/login",
        headers=ORIGIN,
        data={},
    ).status_code == 503


def test_audit_rotation(tmp_path, monkeypatch):

    tmp_path.chmod(0o700)

    path = tmp_path / "security-audit.jsonl"

    journal = security.AuditJournal(path)

    monkeypatch.setattr(
        security,
        "MAX_LOG_BYTES",
        300,
    )

    journal.append({"event": "x" * 150})
    journal.append({"event": "y" * 150})

    assert path.exists()

    assert path.with_suffix(".jsonl.1").exists()

    assert path.stat().st_size <= 300

    assert path.stat().st_mode & 0o077 == 0


def test_frontend_session_awareness():

    for filename in (
        "control_centre.html",
        "workload_centre.html",
    ):

        source = (
            Path("backend/app/api/routes") / filename
        ).read_text()

        assert "carbonflow-session-awareness" in source

        assert 'fetch("/auth/me"' in source

        assert "validate_drafts" in source
