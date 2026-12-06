
"""
CarbonFlow-Edge four-tier fallback integration tests.

All live and forecast inputs are synthetic fixtures.
The static baseline uses the existing documented
CEA baseline service.

No external API, MySQL or Kubernetes resources
are accessed.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.app.services.carbon_intensity import (
    CarbonIntensityError,
    CarbonIntensitySignal,
)

from backend.app.services.carbon_cache import (
    CarbonIntensityCache,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.carbon_baseline import (
    BASELINE_EXPIRATION,
)

from backend.app.services.carbon_fallback import (
    CarbonFallbackEngine,
)


# ==================================================
# 1. TEST FIXTURES
# ==================================================

@pytest.fixture
def as_of():

    return datetime(
        2026, 11, 25, 0, 30,
        tzinfo=timezone.utc,
    )


@pytest.fixture
def engine():

    return CarbonFallbackEngine()


@pytest.fixture
def live(as_of):

    return CarbonIntensitySignal(
        region="IN-SO",
        source="synthetic_live_fixture",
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


@pytest.fixture
def forecast(as_of):

    valid_from = as_of.replace(
        minute=0,
        second=0,
        microsecond=0,
    )

    return CarbonIntensityForecast(
        region="IN-SO",
        source="synthetic_forecast_fixture",
        carbon_intensity_gco2e_per_kwh=(
            Decimal("350")
        ),
        issued_at=(
            valid_from - timedelta(hours=1)
        ),
        valid_from=valid_from,
        valid_until=(
            valid_from + timedelta(hours=1)
        ),
        forecast_method="provider_forecast",
    )


# ==================================================
# 2. LIVE SIGNAL TESTS
# ==================================================

def test_live_signal_has_priority(
    engine, live, forecast, as_of
):

    result = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=live,
        forecasts=[forecast],
        allow_national_proxy=True,
    )

    assert result.available is True
    assert result.tier == 1
    assert result.selection_kind == "live"
    assert result.signal is live
    assert result.carbon_intensity == Decimal("500")
    assert result.unit == "gCO2e/kWh"
    assert result.source == live.source
    assert result.source_region == "IN-SO"
    assert result.lifecycle_co2e_compatible is True
    assert result.advisory_eligible is True
    assert result.scheduling_eligible is True

    assert len(result.attempts) == 1
    assert result.attempts[0].status == "selected"

    assert engine.cache.get(
        "IN-SO", as_of
    ) == live


def test_zero_live_intensity_is_valid(
    engine, live, as_of
):

    zero = replace(
        live,
        carbon_intensity_gco2e_per_kwh=Decimal("0"),
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=zero,
    )

    assert result.tier == 1
    assert result.available is True
    assert result.carbon_intensity == Decimal("0")


def test_estimated_live_signal(
    engine, live, as_of
):

    estimated = replace(
        live,
        is_estimated=True,
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=estimated,
    )

    assert result.tier == 1
    assert result.is_estimated is True
    assert result.data_quality == "provider_estimated"
    assert result.advisory_eligible is True
    assert result.scheduling_eligible is False


def test_duplicate_live_signal(
    engine, live, as_of
):

    first = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=live,
    )

    second = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=live,
    )

    assert first == second
    assert second.tier == 1
    assert engine.cache.size() == 1


# ==================================================
# 3. CACHE FALLBACK TESTS
# ==================================================

def test_missing_live_uses_cache(
    engine, live, as_of
):

    engine.cache.store(live, as_of)

    result = engine.resolve(
        "IN-SO",
        as_of,
    )

    assert result.tier == 2
    assert result.selection_kind == "cache"
    assert result.signal == live
    assert result.advisory_eligible is True
    assert result.scheduling_eligible is False

    assert [
        item.tier for item in result.attempts
    ] == [1, 2]


def test_cache_priority_over_forecast(
    engine, live, forecast, as_of
):

    cached = replace(
        live,
        data_timestamp=as_of - timedelta(hours=3),
        fetched_at=(
            as_of - timedelta(hours=2, minutes=45)
        ),
    )

    engine.cache.store(
        cached,
        cached.fetched_at,
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        forecasts=[forecast],
        allow_national_proxy=True,
    )

    assert result.tier == 2
    assert result.signal == cached


def test_stale_live_falls_back_to_cache(
    engine, live, as_of
):

    engine.cache.store(live, as_of)

    stale = replace(
        live,
        data_timestamp=as_of - timedelta(hours=3),
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=stale,
    )

    assert result.tier == 2
    assert result.signal == live

    assert result.attempts[0].reason == (
        "live_signal_stale_or_unavailable"
    )


def test_wrong_region_live_rejected(
    engine, live, as_of
):

    engine.cache.store(live, as_of)

    wrong_region = replace(
        live,
        region="IN-NO",
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=wrong_region,
    )

    assert result.tier == 2
    assert result.signal == live
    assert result.attempts[0].status == "rejected"
    assert engine.cache.size() == 1


def test_older_live_cannot_override_cache(
    engine, live, as_of
):

    engine.cache.store(live, as_of)

    older = replace(
        live,
        data_timestamp=(
            live.data_timestamp
            - timedelta(minutes=30)
        ),
        carbon_intensity_gco2e_per_kwh=(
            Decimal("900")
        ),
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=older,
    )

    assert result.tier == 2
    assert result.signal == live

    assert result.attempts[0].reason == (
        "live_signal_superseded_by_cache"
    )


def test_conflicting_live_uses_existing_cache(
    engine, live, as_of
):

    engine.cache.store(live, as_of)

    conflicting = replace(
        live,
        carbon_intensity_gco2e_per_kwh=(
            Decimal("800")
        ),
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        live_signal=conflicting,
    )

    assert result.tier == 2
    assert result.signal == live
    assert result.attempts[0].status == "rejected"


def test_future_fetched_cache_rejected(
    engine, live, forecast, as_of
):

    future = replace(
        live,
        fetched_at=as_of + timedelta(minutes=5),
    )

    engine.cache.store(
        future,
        future.fetched_at,
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        forecasts=[forecast],
    )

    assert result.tier == 3
    assert result.attempts[1].status == "rejected"


# ==================================================
# 4. FORECAST FALLBACK TESTS
# ==================================================

def test_forecast_fallback(
    engine, forecast, as_of
):

    result = engine.resolve(
        "IN-SO",
        as_of,
        forecasts=[forecast],
        allow_national_proxy=True,
    )

    assert result.tier == 3
    assert result.selection_kind == "forecast"
    assert result.signal == forecast

    assert result.carbon_intensity == Decimal("350")
    assert result.unit == "gCO2e/kWh"
    assert result.is_estimated is True
    assert result.advisory_eligible is True
    assert result.scheduling_eligible is False

    assert engine.cache.size() == 0


def test_expired_cache_uses_forecast(
    engine, live, forecast, as_of
):

    old = replace(
        live,
        data_timestamp=as_of - timedelta(hours=7),
        fetched_at=(
            as_of - timedelta(hours=6, minutes=45)
        ),
    )

    engine.cache.store(
        old,
        old.fetched_at,
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        forecasts=[forecast],
    )

    assert result.tier == 3
    assert result.attempts[1].status == "unavailable"


def test_stale_forecast_uses_baseline(
    engine, forecast, as_of
):

    stale = replace(
        forecast,
        issued_at=as_of - timedelta(hours=7),
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        forecasts=[stale],
        allow_national_proxy=True,
    )

    assert result.tier == 4
    assert result.attempts[2].status == "unavailable"


def test_future_forecast_not_selected(
    engine, forecast, as_of
):

    future = replace(
        forecast,
        issued_at=as_of + timedelta(minutes=15),
        valid_from=(
            forecast.valid_from + timedelta(hours=1)
        ),
        valid_until=(
            forecast.valid_until + timedelta(hours=1)
        ),
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        forecasts=[future],
        allow_national_proxy=True,
    )

    assert result.tier == 4


def test_conflicting_forecasts_use_baseline(
    engine, forecast, as_of
):

    conflicting = replace(
        forecast,
        carbon_intensity_gco2e_per_kwh=(
            Decimal("900")
        ),
    )

    result = engine.resolve(
        "IN-SO",
        as_of,
        forecasts=[forecast, conflicting],
        allow_national_proxy=True,
    )

    assert result.tier == 4
    assert result.attempts[2].status == "rejected"


# ==================================================
# 5. STATIC BASELINE TESTS
# ==================================================

def test_authorized_national_baseline(
    engine, as_of
):

    result = engine.resolve(
        "IN-SO",
        as_of,
        allow_national_proxy=True,
    )

    assert result.tier == 4
    assert result.selection_kind == "static_baseline"
    assert result.source_region == "IN"
    assert result.requested_region == "IN-SO"

    assert result.carbon_intensity == Decimal("675")
    assert result.unit == "gCO2/kWh"

    assert result.source == (
        "Central Electricity Authority"
    )

    assert result.lifecycle_co2e_compatible is False
    assert result.advisory_eligible is False
    assert result.scheduling_eligible is False
    assert result.signal.uses_national_proxy is True

    assert [
        item.tier for item in result.attempts
    ] == [1, 2, 3, 4]


def test_national_baseline_exact_match(
    engine, as_of
):

    result = engine.resolve(
        "IN",
        as_of,
    )

    assert result.tier == 4
    assert result.signal.uses_national_proxy is False
    assert result.signal.geographical_match == "exact"


def test_unauthorized_baseline_proxy(
    engine, as_of
):

    result = engine.resolve(
        "IN-SO",
        as_of,
        allow_national_proxy=False,
    )

    assert result.available is False
    assert result.tier is None


def test_expired_baseline_unavailable(engine):

    result = engine.resolve(
        "IN-SO",
        BASELINE_EXPIRATION,
        allow_national_proxy=True,
    )

    assert result.available is False
    assert result.tier is None


# ==================================================
# 6. ALL TIERS UNAVAILABLE
# ==================================================

def test_all_tiers_unavailable(engine, as_of):

    result = engine.resolve(
        "IN-UNKNOWN",
        as_of,
        allow_national_proxy=True,
    )

    assert result.available is False
    assert result.selection_kind == "unavailable"

    assert result.tier is None
    assert result.signal is None
    assert result.carbon_intensity is None
    assert result.unit is None
    assert result.source is None
    assert result.source_region is None
    assert result.data_quality is None
    assert result.is_estimated is None

    assert result.advisory_eligible is False
    assert result.scheduling_eligible is False
    assert result.lifecycle_co2e_compatible is False

    assert len(result.attempts) == 4

    assert all(
        item.status == "unavailable"
        for item in result.attempts
    )


def test_invalid_live_object_falls_back(
    engine, forecast, as_of
):

    result = engine.resolve(
        "IN-SO",
        as_of,
        live_signal={"intensity": 500},
        forecasts=[forecast],
    )

    assert result.tier == 3
    assert result.attempts[0].status == "rejected"


# ==================================================
# 7. INVALID REQUEST VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "region",
    ["", "   ", None],
)
def test_invalid_region(engine, as_of, region):

    with pytest.raises(CarbonIntensityError):

        engine.resolve(
            region,
            as_of,
        )


def test_invalid_proxy_permission(
    engine, as_of
):

    with pytest.raises(CarbonIntensityError):

        engine.resolve(
            "IN-SO",
            as_of,
            allow_national_proxy="true",
        )


def test_naive_timestamp_rejected(engine):

    with pytest.raises(CarbonIntensityError):

        engine.resolve(
            "IN-SO",
            datetime(2026, 11, 25),
        )


def test_external_cache_is_shared(
    live, as_of
):

    cache = CarbonIntensityCache()

    first = CarbonFallbackEngine(cache)

    second = CarbonFallbackEngine(cache)

    first.resolve(
        "IN-SO",
        as_of,
        live_signal=live,
    )

    result = second.resolve(
        "IN-SO",
        as_of,
    )

    assert result.tier == 2
    assert result.signal == live
    assert cache.size() == 1
