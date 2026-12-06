
"""
CarbonFlow-Edge carbon estimation API tests.

Milestone 5.12.3

Tests API routing, input validation, response
serialization, provenance and HTTP error handling.

The workload carbon service is mocked at the API
boundary. The real Decimal calculation engine is used.

No production database or Kubernetes resources
are accessed by these tests.
"""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from fastapi.testclient import TestClient

from sqlalchemy.exc import OperationalError

from backend.app.main import app

from backend.app.api.routes import carbon

from backend.app.services.carbon_emissions import (
    CarbonCalculationError,
    calculate_carbon_emissions,
)

from backend.app.services.workload_carbon import (
    WorkloadCarbonEstimate,
    WorkloadCarbonError,
    WorkloadCarbonNotFound,
)


# ==================================================
# 1. ISOLATED API TEST ENVIRONMENT
# ==================================================

@pytest.fixture
def environment(monkeypatch):

    run_id = str(uuid4())

    workload_id = str(uuid4())

    measurement_id = str(uuid4())

    pod_uid = str(uuid4())

    started_at = datetime(
        2026, 11, 24,
        12, 0, 0,
        tzinfo=timezone.utc,
    )

    finished_at = datetime(
        2026, 11, 24,
        12, 2, 0,
        tzinfo=timezone.utc,
    )

    def make_estimate(
        workload_run_id,
        carbon_intensity_gco2e_per_kwh,
    ):

        calculation = calculate_carbon_emissions(

            observed_energy_joules=(
                Decimal("40.064924")
            ),

            carbon_intensity_gco2e_per_kwh=(
                carbon_intensity_gco2e_per_kwh
            ),
        )

        return WorkloadCarbonEstimate(

            measurement_id=measurement_id,

            workload_id=workload_id,

            workload_run_id=workload_run_id,

            pod_uid=pod_uid,

            pod_name="carbonflow-test-pod",

            namespace="carbonflow-jobs",

            node_name="test-node",

            energy_source="Kepler / Intel RAPL",

            measurement_method=(
                "observed_counter_delta"
            ),

            energy_scope=(
                "attributed_cpu_package"
            ),

            energy_zone="package",

            coverage_percent=Decimal("87.5"),

            execution_duration_seconds=(
                Decimal("120")
            ),

            observed_duration_seconds=(
                Decimal("105")
            ),

            sample_count=8,

            extrapolated=False,

            started_at=started_at,

            finished_at=finished_at,

            carbon_intensity_source=(
                "caller_supplied"
            ),

            carbon_intensity_kind=(
                "hypothetical_scenario"
            ),

            grid_intensity_verified=False,

            emissions_scope=(
                "observed_attributed_cpu_package"
            ),

            calculation=calculation,
        )

    estimator = Mock(
        side_effect=make_estimate
    )

    monkeypatch.setattr(
        carbon,
        "estimate_run_carbon",
        estimator,
    )

    with TestClient(app) as client:

        yield SimpleNamespace(

            client=client,

            run_id=run_id,

            workload_id=workload_id,

            measurement_id=measurement_id,

            estimator=estimator,

            path=(
                f"/api/v1/carbon/runs/"
                f"{run_id}/estimate"
            ),
        )


# ==================================================
# 2. API REQUEST HELPER
# ==================================================

def estimate(environment, intensity="500"):

    return environment.client.get(

        environment.path,

        params={
            "carbon_intensity_gco2e_per_kwh": (
                intensity
            )
        },
    )


# ==================================================
# 3. ROUTER REGISTRATION
# ==================================================

def test_carbon_router_registered(environment):

    response = environment.client.get(
        "/openapi.json"
    )

    assert response.status_code == 200

    paths = response.json()["paths"]

    assert "get" in paths[
        "/api/v1/carbon/runs/{run_id}/estimate"
    ]

    assert "/api/v1/health" in paths

    assert "/api/v1/metrics/energy" in paths

    assert "/api/v1/energy/runs/{run_id}" in paths


# ==================================================
# 4. VALID CARBON ESTIMATION
# ==================================================

def test_valid_carbon_estimation(environment):

    response = estimate(environment)

    assert response.status_code == 200

    data = response.json()

    assert data["measurement_id"] == (
        environment.measurement_id
    )

    assert data["workload_id"] == (
        environment.workload_id
    )

    assert data["workload_run_id"] == (
        environment.run_id
    )

    assert data["energy_source"] == (
        "Kepler / Intel RAPL"
    )

    assert data["energy_scope"] == (
        "attributed_cpu_package"
    )

    assert data["emissions_scope"] == (
        "observed_attributed_cpu_package"
    )

    assert data["carbon_intensity_source"] == (
        "caller_supplied"
    )

    assert data["carbon_intensity_kind"] == (
        "hypothetical_scenario"
    )

    assert data["grid_intensity_verified"] is False

    assert data["extrapolated"] is False

    assert data["sample_count"] == 8

    assert Decimal(
        data["coverage_percent"]
    ) == Decimal("87.5")

    calculation = data["calculation"]

    assert isinstance(
        calculation["observed_energy_joules"],
        str,
    )

    assert isinstance(
        calculation["estimated_emissions_gco2e"],
        str,
    )

    assert Decimal(
        calculation["observed_energy_joules"]
    ) == Decimal("40.064924")

    assert Decimal(
        calculation["carbon_intensity_gco2e_per_kwh"]
    ) == Decimal("500")

    assert Decimal(
        calculation["estimated_emissions_gco2e"]
    ).quantize(
        Decimal("0.000000000001")
    ) == Decimal("0.005564572778")

    environment.estimator.assert_called_once_with(

        workload_run_id=environment.run_id,

        carbon_intensity_gco2e_per_kwh=(
            Decimal("500")
        ),
    )


# ==================================================
# 5. ZERO INTENSITY
# ==================================================

def test_zero_carbon_intensity(environment):

    response = estimate(
        environment,
        "0",
    )

    assert response.status_code == 200

    data = response.json()

    assert Decimal(
        data["calculation"][
            "estimated_emissions_gco2e"
        ]
    ) == Decimal("0")

    assert data["grid_intensity_verified"] is False


# ==================================================
# 6. MULTIPLE SCENARIOS
# ==================================================

def test_carbon_scenario_comparison(environment):

    low = estimate(
        environment,
        "250",
    )

    high = estimate(
        environment,
        "500",
    )

    assert low.status_code == 200

    assert high.status_code == 200

    low_data = low.json()

    high_data = high.json()

    assert low_data["measurement_id"] == (
        high_data["measurement_id"]
    )

    low_emissions = Decimal(
        low_data["calculation"][
            "estimated_emissions_gco2e"
        ]
    )

    high_emissions = Decimal(
        high_data["calculation"][
            "estimated_emissions_gco2e"
        ]
    )

    precision = Decimal("0.000000000001")

    assert high_emissions.quantize(
        precision
    ) == (
        low_emissions * Decimal("2")
    ).quantize(precision)

    assert environment.estimator.call_count == 2


# ==================================================
# 7. MISSING CARBON INTENSITY
# ==================================================

def test_missing_carbon_intensity(environment):

    response = environment.client.get(
        environment.path
    )

    assert response.status_code == 422

    environment.estimator.assert_not_called()


# ==================================================
# 8. INVALID RUN UUID
# ==================================================

def test_invalid_run_uuid(environment):

    response = environment.client.get(

        "/api/v1/carbon/runs/not-a-uuid/estimate",

        params={
            "carbon_intensity_gco2e_per_kwh": "500"
        },
    )

    assert response.status_code == 422

    environment.estimator.assert_not_called()


# ==================================================
# 9. INVALID CARBON INTENSITY
# ==================================================

@pytest.mark.parametrize(
    "intensity",
    [
        "-1",
        "NaN",
        "Infinity",
        "1e3",
        "10001",
        "500.1234567",
        "abc",
        "",
    ],
)
def test_invalid_carbon_intensity(
    environment,
    intensity,
):

    response = estimate(
        environment,
        intensity,
    )

    assert response.status_code == 422

    environment.estimator.assert_not_called()


# ==================================================
# 10. MISSING EXECUTION OR MEASUREMENT
# ==================================================

@pytest.mark.parametrize(
    "message",
    [
        "Workload run not found.",
        "Stored energy measurement not found.",
    ],
)
def test_missing_resource(
    environment,
    message,
):

    environment.estimator.side_effect = (
        WorkloadCarbonNotFound(message)
    )

    response = estimate(environment)

    assert response.status_code == 404

    assert response.json()["detail"] == message


# ==================================================
# 11. INELIGIBLE EXECUTION
# ==================================================

def test_ineligible_execution(environment):

    environment.estimator.side_effect = (
        WorkloadCarbonError(
            "Workload execution must be successful."
        )
    )

    response = estimate(environment)

    assert response.status_code == 409


# ==================================================
# 12. INVALID STORED ENERGY
# ==================================================

def test_invalid_stored_energy(environment):

    environment.estimator.side_effect = (
        CarbonCalculationError(
            "Invalid stored energy."
        )
    )

    response = estimate(environment)

    assert response.status_code == 409

    assert response.json()["detail"] == (
        "Stored energy cannot be used "
        "for carbon estimation."
    )


# ==================================================
# 13. DATABASE FAILURE
# ==================================================

def test_database_unavailable(environment):

    environment.estimator.side_effect = (
        OperationalError(

            "SELECT",

            {},

            RuntimeError(
                "Database unavailable"
            ),
        )
    )

    response = estimate(environment)

    assert response.status_code == 503

    assert response.json()["detail"] == (
        "Carbon estimation database unavailable."
    )
