
"""
CarbonFlow-Edge carbon intelligence API tests.

Uses an isolated in-memory fallback engine.

No external API, production database or Kubernetes
resources are accessed.

Live and forecast values are synthetic test fixtures.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from fastapi.testclient import TestClient

from backend.app.main import app

from backend.app.api.routes import carbon_intelligence

from backend.app.services.carbon_intensity import (
    CarbonIntensitySignal,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.carbon_fallback import (
    CarbonFallbackEngine,
)


BASE_PATH = "/api/v1/carbon/intensity"


# ==================================================
# 1. ISOLATED TEST ENVIRONMENT
# ==================================================

@pytest.fixture
def environment(monkeypatch):

    as_of = datetime(
        2026, 11, 25, 0, 30,
        tzinfo=timezone.utc,
    )

    engine = CarbonFallbackEngine()

    monkeypatch.setattr(
        carbon_intelligence,
        "engine",
        engine,
    )

    monkeypatch.setattr(
        carbon_intelligence,
        "utc_now",
        lambda: as_of,
    )

    live = CarbonIntensitySignal(

        region="IN-SO",

        source="synthetic_api_fixture",

        carbon_intensity_gco2e_per_kwh=(
            Decimal("500")
        ),

        data_timestamp=(
            as_of - timedelta(minutes=30)
        ),

        fetched_at=(
            as_of - timedelta(minutes=15)
        ),

        is_estimated=False,
    )

    hour_start = as_of.replace(
        minute=0,
        second=0,
        microsecond=0,
    )

    forecast = CarbonIntensityForecast(

        region="IN-SO",

        source="synthetic_forecast_fixture",

        carbon_intensity_gco2e_per_kwh=(
            Decimal("350")
        ),

        issued_at=(
            hour_start - timedelta(hours=1)
        ),

        valid_from=hour_start,

        valid_until=(
            hour_start + timedelta(hours=1)
        ),

        forecast_method="provider_forecast",
    )

    with TestClient(app) as client:

        yield SimpleNamespace(
            client=client,
            as_of=as_of,
            engine=engine,
            live=live,
            forecast=forecast,
        )


# ==================================================
# 2. ROUTER REGISTRATION
# ==================================================

def test_router_registered(environment):

    response = environment.client.get(
        "/openapi.json"
    )

    assert response.status_code == 200

    paths = response.json()["paths"]

    assert "get" in paths[
        "/api/v1/carbon/intensity/{region}"
    ]

    assert "get" in paths[
        "/api/v1/carbon/intensity/{region}/status"
    ]

    assert "/api/v1/health" in paths

    assert "/api/v1/metrics/energy" in paths

    assert "/api/v1/energy/runs/{run_id}" in paths

    assert (
        "/api/v1/carbon/runs/{run_id}/estimate"
        in paths
    )


# ==================================================
# 3. UNAVAILABLE CARBON INTENSITY
# ==================================================

def test_unavailable_without_proxy(environment):

    response = environment.client.get(
        f"{BASE_PATH}/IN-SO"
    )

    assert response.status_code == 503

    assert response.headers["Cache-Control"] == (
        "no-store"
    )

    data = response.json()

    assert data["available"] is False
    assert data["tier"] is None
    assert data["selection_kind"] == "unavailable"

    assert data["carbon_intensity"] is None
    assert data["unit"] is None
    assert data["source"] is None
    assert data["provenance"] is None

    assert data["scheduling_eligible"] is False
    assert data["advisory_eligible"] is False
    assert data["lifecycle_co2e_compatible"] is False

    assert len(data["attempts"]) == 4


# ==================================================
# 4. AUTHORIZED CEA BASELINE
# ==================================================

def test_authorized_national_proxy(environment):

    response = environment.client.get(
        f"{BASE_PATH}/IN-SO",
        params={"allow_national_proxy": "true"},
    )

    assert response.status_code == 200

    assert response.headers["Cache-Control"] == (
        "no-store"
    )

    data = response.json()

    assert data["available"] is True
    assert data["tier"] == 4

    assert data["selection_kind"] == "static_baseline"

    assert data["requested_region"] == "IN-SO"
    assert data["source_region"] == "IN"

    assert isinstance(data["carbon_intensity"], str)

    assert Decimal(
        data["carbon_intensity"]
    ) == Decimal("675")

    assert data["unit"] == "gCO2/kWh"

    assert data["source"] == (
        "Central Electricity Authority"
    )

    assert data["scheduling_eligible"] is False
    assert data["advisory_eligible"] is False
    assert data["lifecycle_co2e_compatible"] is False

    provenance = data["provenance"]

    assert provenance["kind"] == "static_baseline"

    assert provenance["uses_national_proxy"] is True

    assert provenance["geographical_match"] == (
        "national_proxy"
    )

    assert provenance["publication_version"] == "22.0"

    assert provenance["reporting_period_start"] == (
        "2025-04-01"
    )

    assert provenance[
        "reporting_period_end_exclusive"
    ] == "2026-04-01"

    assert provenance["source_url"].startswith(
        "https://cea.nic.in/"
    )


def test_national_baseline_exact_match(environment):

    response = environment.client.get(
        f"{BASE_PATH}/IN"
    )

    assert response.status_code == 200

    data = response.json()

    assert data["tier"] == 4
    assert data["source_region"] == "IN"

    assert data["provenance"][
        "uses_national_proxy"
    ] is False

    assert data["provenance"][
        "geographical_match"
    ] == "exact"


# ==================================================
# 5. STATUS AND READINESS
# ==================================================

def test_status_when_providers_unavailable(environment):

    response = environment.client.get(
        f"{BASE_PATH}/IN-SO/status"
    )

    assert response.status_code == 200

    assert response.headers["Cache-Control"] == (
        "no-store"
    )

    data = response.json()

    assert data["live_provider_configured"] is False

    assert data["forecast_provider_configured"] is False

    assert data["cache_scope"] == "process_local"

    assert data["live_max_age_seconds"] == 7200

    assert data["cache_max_age_seconds"] == 21600

    assert data["forecast_max_age_seconds"] == 21600

    assert data["national_proxy_allowed"] is False

    assert data["scheduling_actions_enabled"] is False

    assert data["selection"]["available"] is False

    assert data["selection"]["tier"] is None


def test_status_with_authorized_baseline(environment):

    response = environment.client.get(
        f"{BASE_PATH}/IN-SO/status",
        params={"allow_national_proxy": "true"},
    )

    assert response.status_code == 200

    data = response.json()

    assert data["national_proxy_allowed"] is True

    assert data["selection"]["available"] is True

    assert data["selection"]["tier"] == 4

    assert data["scheduling_actions_enabled"] is False


# ==================================================
# 6. INVALID AND UNSUPPORTED INPUTS
# ==================================================

def test_unknown_region_unavailable(environment):

    response = environment.client.get(
        f"{BASE_PATH}/IN-UNKNOWN",
        params={"allow_national_proxy": "true"},
    )

    assert response.status_code == 503

    assert response.json()["available"] is False


@pytest.mark.parametrize(
    "region",
    [
        "in-so",
        "123",
        "IN_SO",
    ],
)
def test_invalid_region(environment, region):

    response = environment.client.get(
        f"{BASE_PATH}/{region}"
    )

    assert response.status_code == 422


def test_invalid_proxy_parameter(environment):

    response = environment.client.get(
        f"{BASE_PATH}/IN-SO",
        params={"allow_national_proxy": "invalid"},
    )

    assert response.status_code == 422


# ==================================================
# 7. CACHED SIGNAL API INTEGRATION
# ==================================================

def test_valid_cached_signal(environment):

    environment.engine.cache.store(
        environment.live,
        environment.as_of,
    )

    response = environment.client.get(
        f"{BASE_PATH}/IN-SO"
    )

    assert response.status_code == 200

    data = response.json()

    assert data["tier"] == 2
    assert data["selection_kind"] == "cache"

    assert Decimal(
        data["carbon_intensity"]
    ) == Decimal("500")

    assert data["unit"] == "gCO2e/kWh"

    assert data["source"] == (
        "synthetic_api_fixture"
    )

    assert data["lifecycle_co2e_compatible"] is True

    assert data["scheduling_eligible"] is False

    provenance = data["provenance"]

    assert provenance["kind"] == "actual"

    assert provenance["data_age_seconds"] == 1800

    assert provenance["accounting_basis"] == (
        "consumption"
    )


def test_expired_cache_uses_baseline(environment):

    expired = replace(

        environment.live,

        data_timestamp=(
            environment.as_of - timedelta(hours=7)
        ),

        fetched_at=(
            environment.as_of
            - timedelta(hours=6, minutes=45)
        ),
    )

    environment.engine.cache.store(
        expired,
        expired.fetched_at,
    )

    response = environment.client.get(
        f"{BASE_PATH}/IN-SO",
        params={"allow_national_proxy": "true"},
    )

    assert response.status_code == 200

    data = response.json()

    assert data["tier"] == 4

    assert data["attempts"][1]["reason"] == (
        "cache_empty_or_expired"
    )


# ==================================================
# 8. FUTURE PROVIDER RESPONSE SERIALIZATION
# ==================================================

def test_live_signal_serialization(environment):

    result = environment.engine.resolve(
        "IN-SO",
        environment.as_of,
        live_signal=environment.live,
    )

    data = carbon_intelligence.serialize_result(
        result
    ).model_dump(mode="json")

    assert data["tier"] == 1
    assert data["selection_kind"] == "live"

    assert data["provenance"]["kind"] == "actual"

    assert data["provenance"][
        "data_age_seconds"
    ] == 1800

    assert data["is_estimated"] is False


def test_forecast_signal_serialization(environment):

    result = environment.engine.resolve(
        "IN-SO",
        environment.as_of,
        forecasts=[environment.forecast],
    )

    data = carbon_intelligence.serialize_result(
        result
    ).model_dump(mode="json")

    assert data["tier"] == 3
    assert data["selection_kind"] == "forecast"

    assert data["is_estimated"] is True

    assert data["scheduling_eligible"] is False

    provenance = data["provenance"]

    assert provenance["kind"] == "forecast"

    assert provenance["forecast_age_seconds"] == 5400

    assert provenance["forecast_method"] == (
        "provider_forecast"
    )


def test_provider_files_and_cache_fallback(environment, tmp_path, monkeypatch):
    import json
    from dataclasses import asdict

    monkeypatch.setenv("CARBONFLOW_ACTUAL_FEED", str(tmp_path))
    item = asdict(environment.live)
    path = tmp_path / "IN-SO.json"
    path.write_text(json.dumps([item], default=str))
    endpoint = "/api/v1/carbon/intensity/IN-SO/status"
    result = environment.client.get(endpoint).json()
    assert result["live_provider_configured"]
    assert result["selection"]["selection_kind"] == "live"
    path.write_text("invalid")
    assert environment.client.get(endpoint).json()["selection"]["selection_kind"] == "cache"


def test_forecast_feed_region_and_units(environment, tmp_path, monkeypatch):
    import json
    from dataclasses import asdict

    monkeypatch.setenv("CARBONFLOW_FORECAST_FEED", str(tmp_path))
    path = tmp_path / "IN-SO.json"
    item = asdict(environment.forecast)
    path.write_text(json.dumps([item], default=str))
    endpoint = "/api/v1/carbon/intensity/IN-SO/status"
    assert environment.client.get(endpoint).json()["selection"]["selection_kind"] == "forecast"
    item.pop("unit")
    path.write_text(json.dumps([item], default=str))
    assert environment.client.get(endpoint).json()["selection"]["tier"] != 3


def test_dashboard_available(environment):
    response = environment.client.get("/")
    assert response.status_code == 200
    assert "Scheduling decisions" in response.text
