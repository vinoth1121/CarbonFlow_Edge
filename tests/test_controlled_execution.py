"""Controlled execution safety regression tests."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app import local_auth as auth
from backend.app import local_rbac as rbac
from backend.app import local_security as security
from backend.app import controlled_execution as execution


ADMIN_PASSWORD = "execution-test-only-password"
OPERATOR_PASSWORD = "operator-test-only-password"
VIEWER_PASSWORD = "viewer-test-only-password"

ORIGIN = {"Origin": auth.ORIGIN}

BASE = execution.BASE


@pytest.fixture(scope="module")
def credentials():

    return (
        auth.create_credentials(ADMIN_PASSWORD),
        rbac.create_secondary_credentials(
            "execution-operator", OPERATOR_PASSWORD
        ),
        rbac.create_secondary_credentials(
            "execution-viewer", VIEWER_PASSWORD
        ),
    )


@pytest.fixture
def setup(tmp_path, credentials):

    tmp_path.chmod(0o700)

    clock = [100.0]

    ledger = execution.Ledger(
        tmp_path / "execution.sqlite3",
        clock=lambda: clock[0],
    )

    core = execution.ControlledCore(
        FastAPI(), ledger
    )

    gateway = rbac.create_gateway(
        core, credentials[0], tmp_path / "users.json"
    )

    gateway.registry.add("operator", credentials[1])
    gateway.registry.add("viewer", credentials[2])

    hardened = security.create_gateway(
        gateway, tmp_path / "security-audit.jsonl"
    )

    def client(role=None):

        session = TestClient(
            hardened,
            base_url=auth.ORIGIN,
            follow_redirects=False,
        )

        if role is not None:

            username, password = {
                "administrator": (
                    credentials[0]["username"],
                    ADMIN_PASSWORD,
                ),
                "operator": (
                    "execution-operator",
                    OPERATOR_PASSWORD,
                ),
                "viewer": (
                    "execution-viewer",
                    VIEWER_PASSWORD,
                ),
            }[role]

            assert session.post(
                "/auth/login",
                headers=ORIGIN,
                data={
                    "username": username,
                    "password": password,
                },
            ).status_code == 303

        return session

    return ledger, client, clock


def post(client, route, body):

    return client.post(
        BASE + route,
        headers=ORIGIN,
        json=body,
    )


def unlock(client):

    assert post(
        client, "/lock", {"locked": False}
    ).status_code == 200


def create(client):

    result = post(client, "/request", {})

    assert result.status_code == 200

    return result.json()["id"]


def approve(client, identifier):

    result = post(
        client, "/approve", {"id": identifier}
    )

    assert result.status_code == 200

    return result.json()["token"]


def test_initial_lock(setup):

    ledger, _, _ = setup

    state = ledger.snapshot()

    assert state["locked"] is True
    assert state["mode"] == "preview"
    assert state["live_execution_enabled"] is False


def test_anonymous_access_denied(setup):

    _, client, _ = setup

    assert client().get(BASE).status_code == 401


def test_viewer_read_only(setup):

    _, client, _ = setup

    viewer = client("viewer")

    assert viewer.get(BASE + "/state").status_code == 200

    assert post(
        viewer, "/request", {}
    ).status_code == 403


def test_operator_cannot_approve(setup):

    _, client, _ = setup

    operator = client("operator")
    identifier = create(operator)

    assert post(
        operator, "/approve", {"id": identifier}
    ).status_code == 403


def test_locked_approval_denied(setup):

    _, client, _ = setup

    admin = client("administrator")
    identifier = create(admin)

    assert post(
        admin, "/approve", {"id": identifier}
    ).status_code == 423


def test_preview_lifecycle(setup):

    ledger, client, _ = setup

    admin = client("administrator")

    identifier = create(admin)
    unlock(admin)
    token = approve(admin, identifier)

    assert token not in str(ledger.snapshot())

    response = post(
        admin, "/launch",
        {"id": identifier, "token": token},
    )

    assert response.status_code == 200
    assert response.json()["state"] == "previewed"
    assert response.json()["job_submitted"] is False
    assert response.json()["scientific_evidence"] is False


def test_single_use_approval(setup):

    _, client, _ = setup

    admin = client("administrator")

    unlock(admin)

    identifier = create(admin)
    token = approve(admin, identifier)

    body = {"id": identifier, "token": token}

    assert post(admin, "/launch", body).status_code == 200
    assert post(admin, "/launch", body).status_code == 409


def test_approval_session_binding(setup):

    _, client, _ = setup

    first = client("administrator")
    second = client("administrator")

    unlock(first)

    identifier = create(first)
    token = approve(first, identifier)

    assert post(
        second, "/launch",
        {"id": identifier, "token": token},
    ).status_code == 403


def test_expired_approval(setup):

    _, client, clock = setup

    admin = client("administrator")

    unlock(admin)

    identifier = create(admin)
    token = approve(admin, identifier)

    clock[0] += execution.TOKEN_SECONDS

    assert post(
        admin, "/launch",
        {"id": identifier, "token": token},
    ).status_code == 409


def test_emergency_lock_revokes_approval(setup):

    ledger, client, _ = setup

    admin = client("administrator")

    unlock(admin)

    identifier = create(admin)
    token = approve(admin, identifier)

    assert post(
        admin, "/lock", {"locked": True}
    ).status_code == 200

    assert ledger.snapshot()["requests"][0][
        "state"
    ] == "cancelled"

    assert post(
        admin, "/launch",
        {"id": identifier, "token": token},
    ).status_code == 423


def test_duplicate_request_denied(setup):

    _, client, _ = setup

    admin = client("administrator")

    create(admin)

    assert post(admin, "/request", {}).status_code == 409


def test_arbitrary_workload_parameters_denied(setup):

    _, client, _ = setup

    admin = client("administrator")

    assert post(
        admin, "/request",
        {"image": "unapproved", "cpu": 99999},
    ).status_code == 422


def test_cross_origin_denied(setup):

    _, client, _ = setup

    admin = client("administrator")

    assert admin.post(
        BASE + "/lock",
        headers={"Origin": "https://untrusted.example"},
        json={"locked": False},
    ).status_code == 403


def test_cancel_pending_request(setup):

    ledger, client, _ = setup

    admin = client("administrator")
    identifier = create(admin)

    assert post(
        admin, "/cancel", {"id": identifier}
    ).status_code == 200

    assert ledger.snapshot()["requests"][0][
        "state"
    ] == "cancelled"

    assert create(admin) != identifier


def test_persistent_ledger(setup):

    ledger, client, _ = setup

    admin = client("administrator")

    identifier = create(admin)
    unlock(admin)
    approve(admin, identifier)

    reopened = execution.Ledger(ledger.path)

    state = reopened.snapshot()

    assert state["locked"] is True
    assert state["requests"][0]["id"] == identifier
    assert state["requests"][0]["state"] == "cancelled"

    assert ledger.path.stat().st_mode & 0o077 == 0


def test_uncertain_submission_not_retried(tmp_path):

    tmp_path.chmod(0o700)

    adapter = MagicMock()
    adapter.mode = "live"
    adapter.submit.side_effect = TimeoutError()

    ledger = execution.Ledger(
        tmp_path / "ledger.sqlite3", adapter
    )

    ledger.set_lock("admin", False)

    identifier = ledger.request("admin")["id"]

    token = ledger.approve(
        "admin", "session-1", identifier
    )["token"]

    result = ledger.launch(
        "admin", "session-1", identifier, token
    )

    assert result["state"] == "unknown"
    assert result["job_submitted"] is None

    with pytest.raises(HTTPException):
        ledger.launch(
            "admin", "session-1", identifier, token
        )

    with pytest.raises(HTTPException):
        ledger.request("admin")

    assert adapter.submit.call_count == 1


def test_kubernetes_job_safety_constraints():

    body = execution.job_manifest("a" * 32)

    spec = body["spec"]
    pod = spec["template"]["spec"]
    container = pod["containers"][0]

    assert body["metadata"]["namespace"] == execution.NAMESPACE

    assert spec["parallelism"] == 1
    assert spec["completions"] == 1
    assert spec["backoffLimit"] == 0
    assert spec["activeDeadlineSeconds"] == 30
    assert spec["ttlSecondsAfterFinished"] == 600

    assert pod["restartPolicy"] == "Never"
    assert pod["automountServiceAccountToken"] is False
    assert pod["hostNetwork"] is False
    assert pod["hostPID"] is False
    assert pod["hostIPC"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True

    assert "@sha256:" in container["image"]

    assert container["resources"]["limits"] == {
        "cpu": "100m",
        "memory": "64Mi",
    }

    assert container["securityContext"][
        "allowPrivilegeEscalation"
    ] is False

    assert container["securityContext"][
        "capabilities"
    ]["drop"] == ["ALL"]

    assert "volumes" not in pod


def test_kubernetes_adapter_uses_fixed_namespace():

    api = MagicMock()
    identifier = "b" * 32

    api.create_namespaced_job.return_value = (
        SimpleNamespace(
            metadata=SimpleNamespace(
                name=execution.job_name(identifier),
                namespace=execution.NAMESPACE,
                uid="test-uid",
            )
        )
    )

    adapter = execution.KubernetesAdapter(api)

    assert adapter.submit(identifier) == (
        "submitted", "test-uid"
    )

    assert api.create_namespaced_job.call_count == 1

    kwargs = api.create_namespaced_job.call_args.kwargs

    assert kwargs["namespace"] == execution.NAMESPACE

    assert kwargs["body"] == execution.job_manifest(identifier)


def test_kubernetes_completion_observed():

    api = MagicMock()
    identifier = "c" * 32

    api.read_namespaced_job.return_value = (
        SimpleNamespace(
            metadata=SimpleNamespace(
                name=execution.job_name(identifier),
                namespace=execution.NAMESPACE,
                uid="test-uid",
                labels={"carbonflow-request-id": identifier},
            ),
            status=SimpleNamespace(
                conditions=[
                    SimpleNamespace(
                        type="Complete", status="True"
                    )
                ]
            ),
        )
    )

    adapter = execution.KubernetesAdapter(api)

    assert adapter.observe(
        identifier, "test-uid"
    ) == ("completed", "test-uid")


def test_direct_execution_api_requires_identity(setup):

    ledger, _, _ = setup

    client = TestClient(
        execution.create_execution_app(ledger)
    )

    assert client.get(BASE + "/state").status_code == 403


def test_execution_frontend_available(setup):

    _, client, _ = setup

    admin = client("administrator")
    result = admin.get(BASE)

    assert result.status_code == 200
    assert "Controlled Workload Execution" in result.text
    assert "Preview mode" in result.text
    assert "Emergency lock" in result.text
    assert "content-security-policy" in result.headers


def test_existing_execution_routes_still_blocked(setup):

    _, client, _ = setup

    admin = client("administrator")

    assert admin.post(
        "/api/v1/workloads",
        headers=ORIGIN,
        json={},
    ).status_code == 403


def test_measured_selection_is_audited_and_cannot_be_replayed(setup, monkeypatch):
    from backend.app.services import measured_container

    ledger, client, clock = setup
    selection = {
        "profile": measured_container.CPU, "node": "asus-tuf-gaming-f16",
        "estimated_end_to_end_seconds": 87, "green_cores": True,
        "deadline": clock[0] + 120, "reason": "only_one_eligible_execution_candidate",
    }
    monkeypatch.setattr(measured_container, "recommend", lambda *args, **kwargs: selection)
    operator = client("operator")
    administrator = client("administrator")
    body = {"deadline_seconds": 120, "green_cores": True}
    assert post(client("viewer"), "/request-measured", body).status_code == 403
    response = post(operator, "/request-measured", body)
    assert response.status_code == 200
    request_id = response.json()["id"]
    assert response.json()["selection"] == selection
    assert post(operator, "/request-measured", body).status_code == 409
    assert post(operator, "/approve", {"id": request_id}).status_code == 403
    unlock(administrator)
    approval = post(administrator, "/approve", {"id": request_id}).json()
    assert approval["selection"] == selection
    launch = {"id": request_id, "token": approval["token"]}
    assert post(administrator, "/launch", launch).json()["state"] == "previewed"
    assert post(administrator, "/launch", launch).status_code == 409
    assert ledger.snapshot()["requests"][0]["selection"] == selection
