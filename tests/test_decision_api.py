
"""Decision API integration tests using isolated SQLite databases."""

from copy import deepcopy
from datetime import datetime
from functools import partial
from types import SimpleNamespace
from uuid import uuid4

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sqlalchemy import create_engine, event, select, func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.models.base import Base
from backend.app.models.workload import Workload
from backend.app.models.scheduling_decision import SchedulingDecision

from backend.app.api.routes import decisions as routes

from backend.app.services import decision_persistence as persistence


PREFIX = "/api/v1/decisions"

PROFILE = "energy-benchmark"

KEY = "synthetic-api-equivalence"


# ==================================================
# 1. ISOLATED DATABASE AND API
# ==================================================

@pytest.fixture
def env(monkeypatch):

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):

        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(
        engine,
        tables=[
            Workload.__table__,
            SchedulingDecision.__table__,
        ],
    )

    factory = sessionmaker(bind=engine)

    workload_id = str(uuid4())
    second_id = str(uuid4())

    with factory.begin() as db:

        for identifier in [workload_id, second_id]:

            db.add(
                Workload(
                    id=identifier,
                    name="decision-api-test",
                    criticality="flexible",
                    status="submitted",
                    cpu_millicores=250,
                    memory_mib=256,
                    allow_delay=True,
                    deadline_at=datetime(
                        2026, 11, 25, 13, 0,
                    ),
                )
            )

    for name in [
        "create_decision",
        "get_decision",
        "list_decisions",
    ]:

        monkeypatch.setattr(
            routes,
            name,
            partial(
                getattr(persistence, name),
                session_factory=factory,
            ),
        )

    app = FastAPI()

    app.include_router(
        routes.router,
        prefix="/api/v1",
    )

    node = {
        "node_name": "synthetic-api-node",
        "region": "IN-SO",
        "ready": True,
        "available_cpu_millicores": 2000,
        "available_memory_mib": 4096,
        "supported_execution_profiles": [PROFILE],
    }

    energy = {
        "estimated_energy_joules": "120",
        "energy_scope": "whole_device",
        "source": "synthetic_energy_model",
        "method": "synthetic_estimate",
    }

    def candidate(identifier, start):

        return {
            "candidate_id": identifier,
            "node": deepcopy(node),
            "execution_profile": PROFILE,
            "planned_start_at": start,
            "estimated_runtime_seconds": 60,
            "equivalence_key": KEY,
            "energy_estimate": deepcopy(energy),
        }

    def forecast(hour, intensity):

        return {
            "region": "IN-SO",
            "source": "synthetic_forecast",
            "carbon_intensity_gco2e_per_kwh": intensity,
            "issued_at": "2026-11-25T08:00:00Z",
            "valid_from": (
                f"2026-11-25T{hour:02d}:00:00Z"
            ),
            "valid_until": (
                f"2026-11-25T{hour + 1:02d}:00:00Z"
            ),
            "forecast_method": "provider_forecast",
        }

    body = {
        "workload_id": workload_id,
        "as_of": "2026-11-25T09:30:00.123456Z",
        "allowed_execution_profiles": [PROFILE],
        "workload_equivalence_key": KEY,
        "candidates": [
            candidate(
                "immediate",
                "2026-11-25T09:30:00.123456Z",
            ),
            candidate(
                "delayed",
                "2026-11-25T10:30:00.123456Z",
            ),
        ],
        "forecasts": [
            forecast(9, "600"),
            forecast(10, "300"),
        ],
    }

    try:

        with TestClient(app) as client:

            yield SimpleNamespace(
                client=client,
                factory=factory,
                workload_id=workload_id,
                second_id=second_id,
                body=body,
            )

    finally:

        engine.dispose()


def create(env, **changes):

    body = deepcopy(env.body)
    body.update(changes)

    return env.client.post(
        PREFIX + "/evaluate",
        json=body,
    )


def count_records(env):

    with env.factory() as db:

        return db.scalar(
            select(func.count())
            .select_from(SchedulingDecision)
        )


# ==================================================
# 2. OPERATING MODES
# ==================================================

def test_modes(env):

    response = env.client.get(PREFIX + "/modes")

    assert response.status_code == 200

    data = response.json()

    assert data["default_mode"] == "observe"
    assert data["supported_modes"] == ["observe", "advise"]
    assert data["disabled_modes"] == ["enforce"]
    assert data["simulation_only"] is True
    assert data["execution_authorized"] is False

    assert response.headers["cache-control"] == "no-store"


# ==================================================
# 3. DECISION CREATION
# ==================================================

@pytest.mark.parametrize("mode", ["observe", "advise"])
def test_create_decision(env, mode):

    response = create(env, mode=mode)

    assert response.status_code == 201

    data = response.json()
    snapshot = data["evaluation_snapshot"]

    assert data["mode"] == mode
    assert data["workload_id"] == env.workload_id
    assert data["execution_authorized"] is False
    assert data["carbon_optimized"] is True
    assert data["evidence_origin"] == "caller_supplied_unverified"

    assert data["evaluated_at"] == "2026-11-25T09:30:00Z"

    assert snapshot["evaluated_at"] == (
        "2026-11-25T09:30:00.123456Z"
    )

    assert snapshot["shadow_candidate"]["candidate_id"] == "delayed"

    assert float(
        snapshot["shadow_predicted_reduction_percent"]
    ) == 50

    if mode == "observe":

        assert data["decision_status"] == "observed"
        assert snapshot["recommendation"] is None

    else:

        assert data["decision_status"] == "carbon_recommendation"
        assert snapshot["recommendation"]["candidate_id"] == "delayed"
        assert snapshot["review_required"] is True

    assert count_records(env) == 1


# ==================================================
# 4. RETRIEVE COMPLETE DECISION
# ==================================================

def test_decision_detail(env):

    created = create(env)

    assert created.status_code == 201

    data = created.json()

    response = env.client.get(
        PREFIX + "/" + data["id"]
    )

    assert response.status_code == 200
    assert response.json() == data


# ==================================================
# 5. HISTORY AND FILTERING
# ==================================================

def test_history_pagination(env):

    records = []

    for _ in range(3):

        response = create(env)
        assert response.status_code == 201
        records.append(response.json())

    first = env.client.get(
        PREFIX,
        params={"limit": 2},
    )

    second = env.client.get(
        PREFIX,
        params={"limit": 2, "offset": 2},
    )

    assert first.status_code == 200
    assert second.status_code == 200

    a = first.json()
    b = second.json()

    assert a["count"] == 2
    assert a["has_more"] is True

    assert b["count"] == 1
    assert b["has_more"] is False

    items = a["items"] + b["items"]

    assert {item["id"] for item in items} == {
        item["id"] for item in records
    }

    assert all(
        "evaluation_snapshot" not in item
        for item in items
    )


def test_workload_and_mode_filter(env):

    assert create(env, mode="observe").status_code == 201

    advise = create(env, mode="advise")
    assert advise.status_code == 201

    assert create(
        env,
        workload_id=env.second_id,
        mode="advise",
    ).status_code == 201

    response = env.client.get(
        PREFIX + "/workloads/" + env.workload_id,
        params={"mode": "advise"},
    )

    assert response.status_code == 200

    page = response.json()

    assert page["count"] == 1
    assert page["items"][0]["id"] == advise.json()["id"]


# ==================================================
# 6. MISSING RECORDS
# ==================================================

@pytest.mark.parametrize("operation", ["create", "history"])
def test_missing_workload(env, operation):

    missing = str(uuid4())

    if operation == "create":

        response = create(
            env,
            workload_id=missing,
        )

    else:

        response = env.client.get(
            PREFIX + "/workloads/" + missing
        )

    assert response.status_code == 404
    assert count_records(env) == 0


def test_missing_decision(env):

    response = env.client.get(
        PREFIX + "/" + str(uuid4())
    )

    assert response.status_code == 404


# ==================================================
# 7. ENFORCEMENT PROTECTION
# ==================================================

def test_enforce_blocked(env, monkeypatch):

    def forbidden(*args, **kwargs):

        pytest.fail(
            "Enforce must not access persistence."
        )

    monkeypatch.setattr(
        routes,
        "create_decision",
        forbidden,
    )

    response = create(env, mode="enforce")

    assert response.status_code == 409
    assert count_records(env) == 0


# ==================================================
# 8. REQUEST VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "case",
    [
        "invalid_uuid",
        "unknown_mode",
        "unknown_field",
        "naive_timestamp",
        "unsupported_profile",
        "floating_energy",
        "non_boolean_ready",
        "negative_runtime",
        "too_many_candidates",
        "too_many_forecasts",
    ],
)
def test_invalid_request(env, case):

    body = deepcopy(env.body)

    if case == "invalid_uuid":
        body["workload_id"] = "not-a-uuid"

    elif case == "unknown_mode":
        body["mode"] = "automatic"

    elif case == "unknown_field":
        body["execution_authorized"] = True

    elif case == "naive_timestamp":
        body["as_of"] = "2026-11-25T09:30:00"

    elif case == "unsupported_profile":
        body["allowed_execution_profiles"] = ["sim-gpu"]

    elif case == "floating_energy":
        body["candidates"][0]["energy_estimate"][
            "estimated_energy_joules"
        ] = 120.5

    elif case == "non_boolean_ready":
        body["candidates"][0]["node"]["ready"] = "true"

    elif case == "negative_runtime":
        body["candidates"][0]["estimated_runtime_seconds"] = -1

    elif case == "too_many_candidates":
        body["candidates"] = [body["candidates"][0]] * 129

    elif case == "too_many_forecasts":
        body["forecasts"] = [body["forecasts"][0]] * 513

    response = env.client.post(
        PREFIX + "/evaluate",
        json=body,
    )

    assert response.status_code == 422
    assert count_records(env) == 0


# ==================================================
# 9. DOMAIN VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "case",
    [
        "zero_energy",
        "threshold_over_100",
        "invalid_forecast_interval",
    ],
)
def test_domain_validation(env, case):

    body = deepcopy(env.body)

    if case == "zero_energy":

        body["candidates"][0]["energy_estimate"][
            "estimated_energy_joules"
        ] = "0"

    elif case == "threshold_over_100":

        body["minimum_improvement_percent"] = "101"

    elif case == "invalid_forecast_interval":

        body["forecasts"][0]["valid_until"] = (
            "2026-11-25T11:00:00Z"
        )

    response = env.client.post(
        PREFIX + "/evaluate",
        json=body,
    )

    assert response.status_code == 422
    assert count_records(env) == 0


# ==================================================
# 10. PAGINATION VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 21},
        {"offset": -1},
    ],
)
def test_invalid_pagination(env, params):

    response = env.client.get(
        PREFIX,
        params=params,
    )

    assert response.status_code == 422


# ==================================================
# 11. DATABASE FAILURE HANDLING
# ==================================================

@pytest.mark.parametrize(
    "operation",
    [
        "create_decision",
        "get_decision",
        "list_decisions",
    ],
)
def test_database_failure(env, monkeypatch, operation):

    def fail(*args, **kwargs):

        raise SQLAlchemyError(
            "Sensitive internal database error."
        )

    monkeypatch.setattr(
        routes,
        operation,
        fail,
    )

    if operation == "create_decision":

        response = create(env)

    elif operation == "get_decision":

        response = env.client.get(
            PREFIX + "/" + str(uuid4())
        )

    else:

        response = env.client.get(PREFIX)

    assert response.status_code == 503

    assert response.json()["detail"] == (
        "Decision database operation unavailable."
    )

    assert "Sensitive" not in response.text


# ==================================================
# 12. MAIN APPLICATION REGISTRATION
# ==================================================

def test_main_app_openapi():

    from backend.app.main import app

    paths = app.openapi()["paths"]

    expected = {
        PREFIX,
        PREFIX + "/modes",
        PREFIX + "/evaluate",
        PREFIX + "/{decision_id}",
        PREFIX + "/workloads/{workload_id}",
    }

    assert expected.issubset(paths)

    assert "/api/v1/health" in paths


# ==================================================
# 13. AUDIT HISTORY MUTATION PROTECTION
# ==================================================

def test_no_audit_mutation_endpoint(env):

    created = create(env)

    assert created.status_code == 201

    decision_id = created.json()["id"]

    url = PREFIX + "/" + decision_id

    assert env.client.delete(url).status_code == 405

    assert env.client.put(
        url,
        json={"execution_authorized": True},
    ).status_code == 405

    assert count_records(env) == 1

    assert env.client.get(url).json() == created.json()


# ==================================================
# 14. UNAVAILABLE DECISION PERSISTENCE
# ==================================================

def test_unavailable_decision_persisted(env):

    response = create(
        env,
        mode="advise",
        candidates=[],
        forecasts=[],
    )

    assert response.status_code == 201

    data = response.json()

    assert data["decision_status"] == "unavailable"

    assert data["evaluation_snapshot"]["recommendation"] is None

    assert data["execution_authorized"] is False

    assert count_records(env) == 1


def test_preflight_is_read_only(env):
    created = create(env, mode="advise").json()
    response = env.client.get(f"/api/v1/decisions/{created['id']}/preflight")
    assert response.status_code == 200
    assert response.json()["execution_authorized"] is False
    assert "blockers" in response.json()["freshness"]
    assert count_records(env) == 1


def test_migration_preview_includes_transfer_cost_and_cooldown(env):
    scenario = dict(current_node="a", target_node="b", remaining_current_gco2e="12",
                    remaining_target_gco2e="6", transfer_gco2e="1", minimum_saving_gco2e="5",
                    cooldown_seconds=300, last_migration_at=None)
    endpoint = PREFIX + "/migration/preview"
    result = env.client.post(endpoint, json=scenario).json()
    assert result["net_saving_gco2e"] == "5"
    assert result["policy_satisfied"]
    assert result["execution_authorized"] is False
    from datetime import datetime, timezone
    scenario.update(last_migration_at=datetime.now(timezone.utc).isoformat(), transfer_gco2e="2")
    result = env.client.post(endpoint, json=scenario).json()
    assert set(result["blockers"]) == {"cooldown_active", "insufficient_net_saving"}
    assert count_records(env) == 0
